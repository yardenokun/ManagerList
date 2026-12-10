"""Adversarial review (lens 1: correctness against the spec) of the work core: projects, tasks, steps, progress caches
and history.

Two kinds of tests live here:

* ``test_defect_*``: each pins one real defect found by reading the code and probing it; it FAILS until the defect is
  fixed (the docstring says what is expected and why that expectation is right);
* every other test is a property the implementation satisfies (kept as a regression net): the spec's progress examples,
  no double counting in nested projects, archive eligibility, "the caches are always fresh" fuzzing against the
  independent ``check_caches`` recomputation, recurrence versus a calendar reference, bulk preview/apply parity,
  atomicity of single operations under an injected failure, and the read-only guarantee.

Everything uses synthetic temporary workspaces and the public services only.
"""

from __future__ import annotations

import calendar
import random
import sqlite3
from datetime import date, timedelta

import pytest
from helpers_work import (
    assert_caches_fresh,
    category,
    db_fingerprint,
    explode_in,
    fake_clock,
    person,
    project,
    project_pct,
    refuses,
    step_task,
    subject,
    tag,
    task,
    task_pct,
    tree,
    unique,
    work_type,
)

from researchmanager.core import history, projects, steps, tasks, work_progress, worktypes
from researchmanager.core import workspace as ws
from researchmanager.errors import RMError, ValidationError


def _cell(conn, sql: str, params: tuple = ()):
    row = conn.execute(sql, params).fetchone()
    return None if row is None else row[0]


# ================================================================================================== DEFECTS


# ---- D1: text search folds typographic quotes/dashes in the title/name but NOT in the other text fields ----------

GERSHAYIM = chr(0x05F4)  # the Hebrew acronym mark (the keyboard types the ASCII quote)
MAQAF = chr(0x05BE)  # the Hebrew hyphen
_TASK_TEXT_FIELDS = ("summary", "description", "notes")
_PROJECT_TEXT_FIELDS = ("summary", "description", "objectives", "notes")


@pytest.mark.parametrize("field", _TASK_TEXT_FIELDS)
@pytest.mark.parametrize(
    ("stored", "typed"),
    [(f"סקירת דמ{GERSHAYIM}ח", 'דמ"ח'), ('סקירת דמ"ח', f"דמ{GERSHAYIM}ח"), (f"שלום{MAQAF}עולם", "שלום-עולם")],
    ids=["gershayim-stored-ascii-typed", "ascii-stored-gershayim-typed", "maqaf-stored-hyphen-typed"],
)
def test_defect_task_search_folds_typography_in_every_searched_field(session, field, stored, typed):
    """The title is searched with ``name_key`` (gershayim/geresh/maqaf/curly quotes fold to their ASCII form), so
    typing the keyboard's ``"`` finds a title written with the Hebrew gershayim. A summary/description/notes search with
    the very same text must behave the same: one search box, one rule (a person cannot know which field holds the
    word). Today only the title matches."""
    in_title = task(session, f"{unique('כותרת')} {stored}")
    in_field = task(session, unique("אחר"), **{field: f"תיאור {stored} סוף"})
    found = {r.id for r in tasks.list_tasks(session.conn, tasks.TaskQuery(text=typed))}
    assert in_title in found  # control: the title folds
    assert in_field in found, f"{field}: {stored!r} not found by {typed!r}"


@pytest.mark.parametrize("field", _PROJECT_TEXT_FIELDS)
def test_defect_project_search_folds_typography_in_every_searched_field(session, field):
    """Same rule for projects: name folds, summary/description/objectives/notes do not."""
    in_name = project(session, unique("מיזם") + f" דמ{GERSHAYIM}ח")
    in_field = project(session, unique("אחר"), **{field: f"בדיקת דמ{GERSHAYIM}ח שנתית"})
    found = {r.id for r in projects.list_projects(session.conn, projects.ProjectQuery(text='דמ"ח'))}
    assert in_name in found
    assert in_field in found, field


# ---- D2: a huge search text / id list leaks a raw sqlite3 error -------------------------------------------------


def _no_sqlite_leak(call) -> None:
    try:
        call()
    except RMError:
        return
    except sqlite3.Error as exc:  # the services promise a ValidationError, never a raw driver error
        pytest.fail(f"raw sqlite3 error leaked: {type(exc).__name__}: {exc}")


_HUGE = {
    "1100-words": " ".join(["א"] * 1100),
    "60000-char-token": "א" * 60000,
}


@pytest.mark.parametrize("name", sorted(_HUGE))
def test_defect_huge_task_search_text_is_not_a_raw_sqlite_error(session, name):
    """Pasting a long text into the search box must give an empty result or a Hebrew refusal. Each word adds an AND
    clause (SQLite's expression depth limit is 1000) and the LIKE pattern has a size limit: both surface as
    ``sqlite3.OperationalError`` today."""
    task(session)
    _no_sqlite_leak(lambda: tasks.list_tasks(session.conn, tasks.TaskQuery(text=_HUGE[name])))
    _no_sqlite_leak(lambda: tasks.count_tasks(session.conn, tasks.TaskQuery(text=_HUGE[name])))


@pytest.mark.parametrize("name", sorted(_HUGE))
def test_defect_huge_project_search_text_is_not_a_raw_sqlite_error(session, name):
    project(session)
    _no_sqlite_leak(lambda: projects.list_projects(session.conn, projects.ProjectQuery(text=_HUGE[name])))
    _no_sqlite_leak(lambda: projects.count_projects(session.conn, projects.ProjectQuery(text=_HUGE[name])))


@pytest.mark.parametrize("field", ["tag_id", "owner_person_id", "category_id"])
def test_defect_huge_id_filter_is_not_a_raw_sqlite_error(session, field):
    """33000 ids make 33000 bound parameters (SQLite's variable limit is 32766)."""
    ids = list(range(1, 33001))
    _no_sqlite_leak(lambda: tasks.list_tasks(session.conn, tasks.TaskQuery(**{field: ids})))
    _no_sqlite_leak(lambda: tasks.count_tasks(session.conn, tasks.TaskQuery(**{field: ids})))


# ---- D3: restore(include_descendants) identifies a batch by a bare timestamp ------------------------------------


def test_defect_restore_with_descendants_keeps_a_separately_archived_task_within_one_clock_tick(session, monkeypatch):
    """Documented rule: "anything archived separately stays archived" (the batch identity is the shared timestamp).
    A task archived on its own and then the project archived in the same clock tick get the identical stamp, so the
    restore cannot tell them apart and wrongly revives the task. Windows' clock is coarse: with the real clock about
    40 % of back-to-back pairs collide. A frozen clock reproduces it deterministically."""
    fake_clock(monkeypatch, step=0.0)
    p = project(session)
    on_its_own = task(session, project_id=p)
    with_project = task(session, project_id=p)
    tasks.archive_task(session, on_its_own)
    projects.archive_project(session, p, include_descendants=True)
    projects.restore_project(session, p, include_descendants=True)
    conn = session.conn
    assert _cell(conn, "SELECT archived_at FROM project WHERE id = ?", (p,)) is None
    assert _cell(conn, "SELECT archived_at FROM task WHERE id = ?", (with_project,)) is None
    assert _cell(conn, "SELECT archived_at FROM task WHERE id = ?", (on_its_own,)) is not None


def test_defect_restore_with_descendants_keeps_a_separately_archived_subproject_within_one_clock_tick(
    session, monkeypatch
):
    fake_clock(monkeypatch, step=0.0)
    root, child, other = project(session), None, None
    child = project(session, parent_id=root)
    other = project(session, parent_id=root)
    projects.archive_project(session, child)  # on its own
    projects.archive_project(session, root, include_descendants=True)
    projects.restore_project(session, root, include_descendants=True)
    conn = session.conn
    assert _cell(conn, "SELECT archived_at FROM project WHERE id = ?", (other,)) is None
    assert _cell(conn, "SELECT archived_at FROM project WHERE id = ?", (child,)) is not None


# ---- D4: duplicates carry an ARCHIVED work type ------------------------------------------------------------------


def test_defect_duplicate_task_does_not_carry_an_archived_work_type(session):
    """``create_task`` / ``update_task`` refuse an archived work type (``archived_ref``) and the duplicate already
    drops an archived category/subject/priority ("a copy is a NEW link"); the work type is copied unconditionally, so
    the copy is a brand-new task pointing at an archived type."""
    wt = work_type(session)
    source = task(session, work_type_id=wt)
    worktypes.archive_work_type(session, wt)
    with refuses("archived_ref"):
        tasks.create_task(session, "חדש", work_type_id=wt)  # the reference rule the copy must obey too
    try:
        copy = tasks.duplicate_task(session, source)
    except ValidationError:
        return
    assert _cell(session.conn, "SELECT work_type_id FROM task WHERE id = ?", (copy,)) != wt


def test_defect_deep_project_copy_does_not_carry_an_archived_work_type(session):
    wt = work_type(session)
    source = project(session, work_type_id=wt)
    task(session, project_id=source, work_type_id=wt)
    worktypes.archive_work_type(session, wt)
    try:
        copy = projects.duplicate_project(session, source, deep=True)
    except ValidationError:
        return
    conn = session.conn
    assert _cell(conn, "SELECT work_type_id FROM project WHERE id = ?", (copy,)) != wt
    leaked = conn.execute(
        "SELECT t.id FROM task t JOIN work_type w ON w.id = t.work_type_id"
        " WHERE t.project_id = ? AND w.archived_at IS NOT NULL",
        (copy,),
    ).fetchall()
    assert leaked == []


# ---- D5: the order of one operation's history rows depends on the clock's resolution ---------------------------


def _complete_with_new_due(make_workspace, monkeypatch, step: float) -> list[tuple[str, str, str]]:
    session = ws.open_workspace(make_workspace(), read_only=False, actor="בודק")
    try:
        fake_clock(monkeypatch, step=step)
        t = task(session, current_due="2026-07-01")
        tasks.update_task(session, t, {"state": "completed", "current_due": "2026-07-10"}, reason="סיבה")
        events = history.entity_history(session.conn, "task", t)
        return [(e.source, e.kind, e.summary) for e in events if e.kind != "task_created"]
    finally:
        session.close()


def test_defect_history_order_of_one_operation_does_not_depend_on_clock_resolution(make_workspace, monkeypatch):
    """The module promises "audit before deadline before progress ... the order the services write them in" and that
    the ordering is by moment then source rank. But ``update_task`` writes the DEADLINE rows first (stamps :07/:08 in a
    ticking clock) and the audit rows after (:09/:10), so with a clock that ticks the history reads
    deadline, deadline, audit, audit, progress, while rows that share one stamp (Windows' coarse real clock does this
    constantly: three consecutive ``utc_now()`` calls are equal) read audit, audit, deadline, deadline, progress.
    The same operation must read the same on every machine."""
    ticking = _complete_with_new_due(make_workspace, monkeypatch, step=1.0)
    tied = _complete_with_new_due(make_workspace, monkeypatch, step=0.0)
    assert ticking, "scenario produced no events"
    assert sorted(ticking) == sorted(tied)  # same events ...
    assert ticking == tied  # ... in the same order


# ---- D6: hostile TYPES in query objects / history sources raise TypeError ------------------------------------


@pytest.mark.parametrize(
    "call",
    [
        pytest.param(lambda c, t: tasks.list_tasks(c, tasks.TaskQuery(states=5)), id="task-states-int"),
        pytest.param(lambda c, t: tasks.list_tasks(c, tasks.TaskQuery(order_by=[])), id="task-order_by-list"),
        pytest.param(lambda c, t: tasks.list_tasks(c, tasks.TaskQuery(order_by={})), id="task-order_by-dict"),
        pytest.param(lambda c, t: projects.list_projects(c, projects.ProjectQuery(states=5)), id="project-states-int"),
        pytest.param(lambda c, t: projects.list_projects(c, projects.ProjectQuery(order_by=[])), id="project-order_by-list"),
        pytest.param(lambda c, t: history.entity_history(c, "task", t, sources=5), id="history-sources-int"),
        pytest.param(lambda c, t: history.entity_history(c, "task", t, sources=[{}]), id="history-sources-unhashable"),
    ],
)
def test_defect_hostile_query_field_types_are_validation_errors(session, call):
    """Every other hostile value of these services is a ``ValidationError`` (``test_work_services_hostile``); the
    ``states`` / ``order_by`` fields of the query objects and the ``sources`` of the history call crash with a raw
    ``TypeError`` (``'int' object is not iterable`` / ``unhashable type``) instead."""
    task_id = task(session)
    with pytest.raises(ValidationError):
        call(session.conn, task_id)


# ================================================================================================== PROPERTIES


# ---- progress: the spec's examples ---------------------------------------------------------------------------------


def test_spec_examples_three_of_five_is_sixty_and_five_more_steps_make_it_thirty(session):
    t = step_task(session, 5, 3)
    assert task_pct(session.conn, t) == pytest.approx(60.0)
    steps.add_steps(session, t, [unique("צעד") for _ in range(5)])
    assert task_pct(session.conn, t) == pytest.approx(30.0)
    assert_caches_fresh(session.conn)


def test_spec_empty_project_has_no_progress_not_zero_and_not_one_hundred(session):
    p = project(session)
    assert project_pct(session.conn, p) is None
    child = project(session, parent_id=p)
    assert project_pct(session.conn, p) is None
    assert project_pct(session.conn, child) is None
    task(session, project_id=child)
    assert project_pct(session.conn, p) == pytest.approx(0.0)


def test_nested_projects_do_not_double_count_a_task(session):
    root, child = tree(session, 2)
    done = task(session, project_id=child, state="completed")
    task(session, project_id=child)
    assert project_pct(session.conn, child) == pytest.approx(50.0)
    assert project_pct(session.conn, root) == pytest.approx(50.0)
    task(session, project_id=root)  # the root's own task is one of three, the child's tasks are not counted twice
    assert project_pct(session.conn, root) == pytest.approx(100.0 / 3.0)
    assert done > 0
    assert_caches_fresh(session.conn)


def test_archived_unfinished_task_leaves_the_denominator_and_comes_back_on_restore(session):
    p = project(session)
    finished = task(session, project_id=p, state="completed")
    open_task = task(session, project_id=p)
    assert project_pct(session.conn, p) == pytest.approx(50.0)
    tasks.archive_task(session, open_task)
    assert project_pct(session.conn, p) == pytest.approx(100.0)
    tasks.restore_task(session, open_task)
    assert project_pct(session.conn, p) == pytest.approx(50.0)
    tasks.archive_task(session, finished)  # archived FINISHED work still counts as done work
    assert project_pct(session.conn, p) == pytest.approx(50.0)
    assert_caches_fresh(session.conn)


def test_cancelled_work_is_neither_done_nor_pending(session):
    p = project(session)
    task(session, project_id=p, state="completed")
    gone = task(session, project_id=p)
    tasks.set_state(session, gone, "cancelled")
    assert project_pct(session.conn, p) == pytest.approx(100.0)
    only_cancelled = project(session)
    task(session, project_id=only_cancelled, state="cancelled")
    assert project_pct(session.conn, only_cancelled) is None


def test_history_row_only_on_a_real_progress_change(session):
    t = step_task(session, 2, 0)
    before = _cell(session.conn, "SELECT COUNT(*) FROM progress_history WHERE entity_kind = 'task' AND entity_id = ?", (t,))
    assert work_progress.refresh_task(session, t) is False
    after = _cell(session.conn, "SELECT COUNT(*) FROM progress_history WHERE entity_kind = 'task' AND entity_id = ?", (t,))
    assert before == after


# ---- the caches are always fresh (fuzz over every state-changing operation) ----------------------------------------


def _random_operation(session, rng: random.Random, pool: dict[str, list[int]]) -> None:
    conn = session.conn
    pick = rng.randrange(14)
    live_p = [i for i in pool["p"] if _cell(conn, "SELECT 1 FROM project WHERE id = ?", (i,))]
    live_t = [i for i in pool["t"] if _cell(conn, "SELECT 1 FROM task WHERE id = ?", (i,))]
    if pick == 0 or not live_p:
        parent = rng.choice([None, *live_p]) if live_p else None
        pool["p"].append(projects.create_project(session, unique("פרויקט"), parent_id=parent))
    elif pick == 1:
        pool["t"].append(tasks.create_task(session, unique("משימה"), project_id=rng.choice([None, *live_p])))
    elif pick == 2 and live_t:
        tasks.set_state(session, rng.choice(live_t), rng.choice(["not_started", "in_progress", "completed", "cancelled", "blocked"]))
    elif pick == 3 and live_t:
        steps.add_step(session, rng.choice(live_t), unique("צעד"))
    elif pick == 4 and live_t:
        t = rng.choice(live_t)
        rows = steps.list_steps(conn, t)
        if rows:
            steps.set_step_state(session, rng.choice(rows).id, rng.choice(["open", "done", "na"]))
    elif pick == 5 and live_t:
        tasks.archive_task(session, rng.choice(live_t))
    elif pick == 6 and live_t:
        tasks.restore_task(session, rng.choice(live_t), new_project_id=rng.choice([None, *live_p]))
    elif pick == 7 and live_p:
        projects.archive_project(session, rng.choice(live_p), include_descendants=rng.random() < 0.6)
    elif pick == 8 and live_p:
        projects.restore_project(session, rng.choice(live_p), include_descendants=rng.random() < 0.6)
    elif pick == 9 and live_t:
        tasks.transfer_tasks(session, [rng.choice(live_t)], rng.choice([None, *live_p]))
    elif pick == 10 and live_p:
        projects.move_project(session, rng.choice(live_p), rng.choice([None, *live_p]))
    elif pick == 11 and live_t:
        tasks.delete_task(session, rng.choice(live_t))
    elif pick == 12 and live_p:
        projects.set_state(session, rng.choice(live_p), rng.choice(["not_started", "in_progress", "completed", "cancelled"]))
    elif pick == 13 and live_t:
        pool["t"].append(tasks.duplicate_task(session, rng.choice(live_t)))


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_fuzz_progress_caches_are_always_fresh_and_a_refused_operation_changes_nothing(session, seed):
    rng = random.Random(seed)
    pool: dict[str, list[int]] = {"p": [], "t": []}
    conn = session.conn
    succeeded = 0
    for _ in range(90):
        before = db_fingerprint(conn)
        try:
            _random_operation(session, rng, pool)
            succeeded += 1
        except ValidationError:
            assert db_fingerprint(conn) == before, "a refused operation wrote something"
        assert_caches_fresh(conn)
    assert succeeded >= 45, "the fuzz must mostly exercise real operations, not refusals"
    report = work_progress.recompute_all(session)
    assert (report.tasks_repaired, report.projects_repaired) == (0, 0)


# ---- recurrence versus an independent calendar reference ----------------------------------------------------------


_WEEKDAYS = ["sun", "mon", "tue", "wed", "thu", "fri", "sat"]


def _add_months(day: date, months: int) -> date:
    index = day.year * 12 + day.month - 1 + months
    year, month = divmod(index, 12)
    month += 1
    return date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


def _reference(rule: dict, start: date, n: int) -> list[date]:
    freq, interval = rule["frequency"], rule.get("interval", 1)
    until = date.fromisoformat(rule["until"]) if "until" in rule else None
    limit = min(n, rule.get("count", 10**9))
    out: list[date] = []

    def accept(day: date) -> bool:
        if len(out) >= limit or (until is not None and day > until):
            return False
        out.append(day)
        return True

    if freq == "daily":
        k = 0
        while accept(start + timedelta(days=k * interval)):
            k += 1
    elif freq == "weekly":
        wanted = {_WEEKDAYS.index(w) for w in rule.get("weekdays", [_WEEKDAYS[(start.weekday() + 1) % 7]])}
        sunday = start - timedelta(days=(start.weekday() + 1) % 7)
        day = start
        while len(out) < limit and (until is None or day <= until):
            weeks = (day - sunday).days // 7
            if weeks % interval == 0 and (day.weekday() + 1) % 7 in wanted:
                out.append(day)
            day += timedelta(days=1)
    elif freq == "monthly":
        k = 0
        while accept(_add_months(start, k * interval)):
            k += 1
    else:
        k = 0
        while accept(_add_months(start, 12 * k * interval)):
            k += 1
    return out


def test_recurrence_matches_an_independent_calendar_reference():
    rng = random.Random(7)
    for _ in range(400):
        rule: dict = {"frequency": rng.choice(["daily", "weekly", "monthly", "yearly"]), "interval": rng.randint(1, 5)}
        start = date(2024, 1, 1) + timedelta(days=rng.randint(0, 1500))
        if rule["frequency"] == "weekly" and rng.random() < 0.7:
            rule["weekdays"] = rng.sample(_WEEKDAYS, rng.randint(1, 4))
        end = rng.choice(["none", "count", "until"])
        if end == "count":
            rule["count"] = rng.randint(1, 12)
        elif end == "until":
            rule["until"] = (start + timedelta(days=rng.randint(0, 400))).isoformat()
        n = rng.randint(0, 25)
        got = tasks.next_occurrences(rule, start, n)
        assert got == _reference(rule, start, n), (rule, start, n)
        assert got == sorted(set(got))


def test_recurrence_month_end_clamps_without_drifting():
    rule = {"frequency": "monthly"}
    got = tasks.next_occurrences(rule, "2026-01-31", 5)
    assert got == [date(2026, 1, 31), date(2026, 2, 28), date(2026, 3, 31), date(2026, 4, 30), date(2026, 5, 31)]
    leap = tasks.next_occurrences({"frequency": "yearly"}, "2024-02-29", 3)
    assert leap == [date(2024, 2, 29), date(2025, 2, 28), date(2026, 2, 28)]


# ---- bulk preview / apply parity ---------------------------------------------------------------------------------


def test_bulk_preview_matches_what_apply_does(session):
    conn = session.conn
    dated = [task(session, current_due=f"2026-07-{day:02d}") for day in (1, 5, 9)]
    undated = task(session)
    archived = task(session, current_due="2026-07-03")
    tasks.archive_task(session, archived)
    ids = [*dated, undated, archived, 987654]
    preview = {r.task_id: r for r in tasks.preview_bulk_update(conn, ids, {"shift_due_days": 3})}
    assert [preview[i].status for i in dated] == ["change"] * 3
    assert preview[undated].skip_code == "no_due_date"
    assert preview[archived].skip_code == "item_archived"
    assert preview[987654].skip_code == "entity_not_found"

    before = db_fingerprint(conn)
    with pytest.raises(ValidationError) as info:
        tasks.bulk_update_tasks(session, ids, {"shift_due_days": 3})
    assert info.value.code == "bulk_blocked"
    assert db_fingerprint(conn) == before  # all or nothing

    result = tasks.bulk_update_tasks(session, ids, {"shift_due_days": 3}, skip_blocked=True)
    assert (result.changed, result.skipped) == (3, 3)
    for i in dated:
        assert _cell(conn, "SELECT current_due FROM task WHERE id = ?", (i,)) == preview[i].new["current_due"]
    assert _cell(conn, "SELECT current_due FROM task WHERE id = ?", (archived,)) == "2026-07-03"
    batch = {r["batch_uid"] for i in dated for r in conn.execute(
        "SELECT batch_uid FROM audit_log WHERE entity_kind = 'task' AND entity_id = ? AND operation = 'task_updated'",
        (i,),
    )}
    assert batch == {result.batch_uid}
    assert_caches_fresh(conn)


def test_bulk_second_identical_apply_is_unchanged_not_changed(session):
    ids = [task(session, priority_id=None) for _ in range(3)]
    level = _cell(session.conn, "SELECT id FROM priority_level ORDER BY rank LIMIT 1")
    first = tasks.bulk_update_tasks(session, ids, {"priority_id": level})
    again = tasks.bulk_update_tasks(session, ids, {"priority_id": level})
    assert (first.changed, again.changed, again.unchanged, again.batch_uid) == (3, 0, 3, None)


# ---- steps keep a dense, stable order ----------------------------------------------------------------------------


@pytest.mark.parametrize("seed", [11, 12])
def test_step_order_follows_a_list_model_under_random_moves_removals_and_restores(session, seed):
    rng = random.Random(seed)
    t = task(session)
    conn = session.conn
    ids = steps.add_steps(session, t, [unique("צעד") for _ in range(6)])
    model = list(ids)
    removed: dict[int, int] = {}  # step id -> the position it had when it was removed (restore puts it back there)
    for _ in range(60):
        action = rng.choice(["move", "remove", "restore", "add", "reorder"])
        if action == "move" and model:
            sid, pos = rng.choice(model), rng.randint(1, len(model))
            steps.move_step(session, sid, pos)
            model.remove(sid)
            model.insert(pos - 1, sid)
        elif action == "remove" and model:
            sid = rng.choice(model)
            steps.remove_step(session, sid)
            removed[sid] = model.index(sid) + 1
            model.remove(sid)
        elif action == "restore" and removed:
            sid = rng.choice(sorted(removed))
            position = removed.pop(sid)
            steps.restore_step(session, sid)
            model.insert(min(position, len(model) + 1) - 1, sid)
        elif action == "add":
            model.append(steps.add_step(session, t, unique("צעד")))
        elif action == "reorder" and len(model) > 1:
            model = rng.sample(model, len(model))
            steps.reorder_steps(session, t, model)
        live = steps.list_steps(conn, t)
        assert [s.id for s in live] == model
        assert [s.position for s in live] == list(range(1, len(model) + 1))
        assert_caches_fresh(conn)


# ---- atomicity of single operations ------------------------------------------------------------------------------


def _single_operations(session):
    p = project(session)
    child = project(session, parent_id=p)
    t = step_task(session, 2, 1, project_id=child)
    other = project(session)
    open_step = steps.list_steps(session.conn, t)[1].id
    return {
        "create_task": lambda: tasks.create_task(session, "חדשה", project_id=child),
        "complete": lambda: tasks.set_state(session, t, "completed"),
        "archive_task": lambda: tasks.archive_task(session, t),
        "duplicate_task": lambda: tasks.duplicate_task(session, t),
        "transfer": lambda: tasks.transfer_tasks(session, [t], other),
        "step_done": lambda: steps.set_step_state(session, open_step, "done"),
        "add_step": lambda: steps.add_step(session, t, "עוד"),
        "archive_tree": lambda: projects.archive_project(session, p, include_descendants=True),
        "move_project": lambda: projects.move_project(session, child, other),
        "duplicate_deep": lambda: projects.duplicate_project(session, p, deep=True),
    }


@pytest.mark.parametrize(
    "name",
    ["create_task", "complete", "archive_task", "duplicate_task", "transfer", "step_done", "add_step", "archive_tree",
     "move_project", "duplicate_deep"],
)
def test_a_failure_while_refreshing_the_progress_caches_rolls_the_whole_operation_back(session, monkeypatch, name):
    operations = _single_operations(session)
    before = db_fingerprint(session.conn)
    for function in ("refresh_task", "refresh_tasks", "refresh_projects", "refresh_project_chain"):
        explode_in(monkeypatch, work_progress, function)
    with pytest.raises(RuntimeError):
        operations[name]()
    assert db_fingerprint(session.conn) == before


# ---- read-only means zero writes --------------------------------------------------------------------------------


def test_read_only_session_refuses_every_work_mutation_and_writes_nothing(ro_session):
    conn = ro_session.conn
    before = db_fingerprint(conn)
    attempts = [
        lambda: tasks.create_task(ro_session, "x"),
        lambda: projects.create_project(ro_session, "x"),
        lambda: tasks.update_task(ro_session, 1, {"notes": "x"}),
        lambda: tasks.set_state(ro_session, 1, "completed"),
        lambda: tasks.archive_task(ro_session, 1),
        lambda: tasks.delete_task(ro_session, 1),
        lambda: tasks.bulk_update_tasks(ro_session, [1], {"state": "completed"}),
        lambda: tasks.transfer_tasks(ro_session, [1], None),
        lambda: projects.archive_project(ro_session, 1, include_descendants=True),
        lambda: projects.move_project(ro_session, 1, None),
        lambda: steps.add_step(ro_session, 1, "x"),
        lambda: steps.set_step_state(ro_session, 1, "done"),
        lambda: work_progress.recompute_all(ro_session),
        lambda: work_progress.refresh_task(ro_session, 1),
    ]
    for attempt in attempts:
        with pytest.raises(RMError):
            attempt()
    assert db_fingerprint(conn) == before
    assert tasks.list_tasks(conn) == []  # reads still work


# ---- classification filters agree with a direct model of the rows -------------------------------------------------


def test_task_filters_match_a_direct_model(session):
    rng = random.Random(5)
    conn = session.conn
    people = [person(session) for _ in range(3)]
    tag_ids = [tag(session) for _ in range(3)]
    cats = [category(session) for _ in range(2)]
    top = subject(session)
    sub = subject(session, parent_id=top)
    other = subject(session)
    p_ids = tree(session, 3)
    made = []
    for _ in range(40):
        made.append(
            task(
                session,
                unique("משימה"),
                project_id=rng.choice([None, *p_ids]),
                category_id=rng.choice([None, *cats]),
                subject_id=rng.choice([None, top, sub, other]),
                owner_person_id=rng.choice([None, *people]),
                tag_ids=rng.sample(tag_ids, rng.randint(0, 2)),
                current_due=rng.choice([None, "2026-06-10", "2026-07-01", "2026-08-01"]),
            )
        )
    for t in rng.sample(made, 8):
        tasks.archive_task(session, t)
    rows = {r.id: r for r in tasks.list_tasks(conn, tasks.TaskQuery(include_archived=True))}
    below = {p_ids[0]: set(p_ids), p_ids[1]: set(p_ids[1:]), p_ids[2]: {p_ids[2]}}
    tag_of: dict[int, set[int]] = {}
    for r in conn.execute("SELECT task_id, tag_id FROM task_tag"):
        tag_of.setdefault(r["task_id"], set()).add(r["tag_id"])
    for _ in range(120):
        q: dict = {}
        want: list = []
        if rng.random() < 0.4:
            pid = rng.choice(p_ids)
            q["project_id"] = pid
            want.append(lambda r, pid=pid: r.project_id in below[pid])
        if rng.random() < 0.3:
            cid = rng.choice(cats)
            q["category_id"] = cid
            want.append(lambda r, cid=cid: r.category_id == cid)
        if rng.random() < 0.3:
            sid = rng.choice([top, sub, other])
            q["subject_id"] = sid
            group = {top: {top, sub}, sub: {sub}, other: {other}}[sid]
            want.append(lambda r, group=group: r.subject_id in group)
        if rng.random() < 0.3:
            tg = rng.choice(tag_ids)
            q["tag_id"] = tg
            want.append(lambda r, tg=tg: tg in tag_of.get(r.id, set()))
        if rng.random() < 0.3:
            q["due_from"] = "2026-06-30"
            want.append(lambda r: r.current_due is not None and r.current_due >= "2026-06-30")
        if rng.random() < 0.3:
            q["due_to"] = "2026-07-01"
            want.append(lambda r: r.current_due is not None and r.current_due <= "2026-07-01")
        archived_mode = rng.choice(["live", "all", "only"])
        if archived_mode == "all":
            q["include_archived"] = True
        elif archived_mode == "only":
            q["only_archived"] = True
        got = {r.id for r in tasks.list_tasks(conn, tasks.TaskQuery(**q))}
        expected = {
            i for i, r in rows.items()
            if all(w(r) for w in want)
            and (archived_mode == "all" or (r.archived_at is not None) == (archived_mode == "only"))
        }
        assert got == expected, q
        assert tasks.count_tasks(conn, tasks.TaskQuery(**q)) == len(expected)
