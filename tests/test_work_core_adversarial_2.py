"""Adversarial review (lens 2: integrity and safety) of the work core: projects, tasks, steps, progress caches, history.

Independent of the engineer's own tests. Nothing here edits an implementation file. The techniques:

* **Write-by-write fault injection.** For every compound service operation the SQLite authorizer of the session
  connection denies the N-th row write (INSERT / UPDATE / DELETE, trigger work included) for EVERY N the operation
  performs. Whatever the failure point, the touched tables must be byte-identical afterwards (no partial state, no
  stray audit / history rows) and the connection must be usable. This reaches failure points that monkeypatching a
  helper at the end of the operation cannot.
* **Read-only sweep by introspection.** Every public ``session``-taking function of the work modules must refuse a
  read-only session with ``ReadOnlyWorkspace`` and leave the file byte-identical (a newly added mutator that forgets
  ``require_writable`` is caught without anyone updating a list).
* **Audit completeness**, **DB-level bypasses**, **cache == fresh computation** under a wider random walk than the
  engineer's, **statement counts** of the list reads (no N+1) and 2000-row sanity.
"""

from __future__ import annotations

import inspect
import itertools
import random
import sqlite3
from types import SimpleNamespace

import pytest
from helpers_work import (
    add_steps,
    audit_changes,
    audit_rows,
    category,
    db_fingerprint,
    fake_clock,
    file_sha256,
    person,
    priority,
    project,
    subject,
    tag,
    task,
    work_type,
)

from researchmanager.core import (
    history,
    projects,
    steps,
    tasks,
    work_common,
    work_progress,
    worktypes,
)
from researchmanager.errors import ReadOnlyWorkspace, ValidationError

TABLES = (
    "task", "project", "step", "task_member", "project_member", "task_tag", "project_tag", "comment",
    "task_dependency", "project_relation", "audit_log", "deadline_history", "progress_history", "person", "tag",
    "category", "subject", "priority_level", "status_label", "work_type", "task_field_value",
    "project_field_value", "task_field_choice", "project_field_choice", "deadline_policy", "field_definition",
)
WRITES = (sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE)


# ------------------------------------------------------------------------------------------------ the world


@pytest.fixture
def w(session):
    """A populated workspace: projects (a tree, an empty one, an archived branch), tasks with steps, people, tags,
    a typed custom field, comments, dependencies, relations."""
    s = session
    world = SimpleNamespace(s=s, conn=s.conn)
    world.p1, world.p2, world.p3 = person(s), person(s), person(s)
    world.g1, world.g2, world.g3 = tag(s), tag(s), tag(s)
    world.cat, world.prio, world.subj = category(s), priority(s), subject(s)
    world.wt = work_type(s)
    world.fid = worktypes.create_field(s, world.wt, "שדה בדיקה", "text")
    world.P = project(s, "פרויקט ראשי", leader_person_id=world.p1, participant_ids=[world.p2], tag_ids=[world.g1])
    world.S = project(s, "תת פרויקט", parent_id=world.P)
    world.Q = project(s, "פרויקט שני")
    world.E = project(s, "ריק")
    world.A = task(s, "משימה א", project_id=world.P, owner_person_id=world.p1, collaborator_ids=[world.p2],
                   tag_ids=[world.g1], current_due="2026-07-01", planned_start="2026-06-01")
    world.B = task(s, "משימה ב", project_id=world.P, estimated_effort_h=4)
    world.C = task(s, "משימה ג", project_id=world.S)
    world.D = task(s, "משימה ד", project_id=world.Q)
    world.F = task(s, "בלי היסטוריה")  # projectless, only ever created: deletable
    world.steps = add_steps(s, world.A, 3, done=1)
    world.stepsB = add_steps(s, world.B, 2)
    steps.remove_step(s, world.steps[2])  # a removed step (restorable)
    world.removed = world.steps[2]
    world.H = task(s, "הושלמה", project_id=world.P, state="completed")
    world.G = task(s, "בארכיון", project_id=world.P)
    tasks.archive_task(s, world.G)
    tasks.add_dependency(s, world.A, world.B)
    world.comment = tasks.add_comment(s, world.A, "הערה ראשונה")
    world.pcomment = projects.add_comment(s, world.P, "הערה לפרויקט")
    projects.add_relation(s, world.P, world.Q, "קשור")
    world.R = project(s, "בארכיון עם ענפים")
    world.RS = project(s, "ענף", parent_id=world.R)
    world.RT = task(s, "משימה בענף", project_id=world.RS)
    projects.archive_project(s, world.R, include_descendants=True)
    return world


# ------------------------------------------------------------------------------------------------ fault injection


def _fail_at(conn, op, n: int, prepare=None):
    """Run *op* inside an outer transaction with its n-th row write denied.

    Returns ``(fired, error, unchanged)``: whether the n-th write existed (the authorizer is consulted when a
    statement is compiled, so a statement the driver had cached before is compiled once more after the authorizer
    changes: counting writes up front is unreliable, hence the sweep runs until a denial no longer fires)."""
    conn.execute("BEGIN IMMEDIATE")
    if prepare is not None:
        prepare()
    before = db_fingerprint(conn, TABLES)
    seen = [0]
    fired = [False]

    def deny(action, *_):
        if action in WRITES:
            seen[0] += 1
            if seen[0] == n:
                fired[0] = True
                return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    conn.set_authorizer(deny)
    error = None
    try:
        op()
    except Exception as exc:  # noqa: BLE001
        error = exc
    finally:
        conn.set_authorizer(None)
    unchanged = db_fingerprint(conn, TABLES) == before
    if conn.in_transaction:
        conn.execute("ROLLBACK")
    return fired[0], error, unchanged


def _runs_clean(conn, op, prepare=None) -> None:
    """The operation succeeds on the untouched world (so a sweep failure is about the denied write, nothing else)."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        if prepare is not None:
            prepare()
        op()
    finally:
        conn.execute("ROLLBACK")


def _sweep(conn, name: str, op, prepare=None, limit: int = 400) -> tuple[int, list[str]]:
    """Deny write 1, 2, 3... of *op* until a denial no longer fires. Returns (writes swept, problems)."""
    problems: list[str] = []
    n = 0
    for n in range(1, limit + 1):
        fired, error, unchanged = _fail_at(conn, op, n, prepare)
        if not fired:
            n -= 1
            break
        if error is None:
            problems.append(f"{name}: write {n} was denied but the operation reported success (swallowed?)")
        elif not unchanged:
            problems.append(f"{name}: write {n} failed ({type(error).__name__}) and left partial state")
    else:
        problems.append(f"{name}: more than {limit} writes")
    return n, problems


def _damage(w):
    """A write that bypasses the services: the caches of task B go stale."""
    w.conn.execute("UPDATE step SET state = 'done', fraction = 1 WHERE id = ?", (w.stepsB[0],))


def _operations(w):
    """Every compound service operation, as ``name -> zero-argument call`` (each succeeds on the fresh world)."""
    s = w.s
    ops = {
        "create_task.full": lambda: tasks.create_task(
            s, "חדשה מלאה", project_id=w.P, summary="ס", description="ת", category_id=w.cat, work_type_id=w.wt,
            subject_id=w.subj, priority_id=w.prio, state="completed", planned_start="2026-06-01",
            current_due="2026-06-30", estimated_effort_h=3, progress_mode="manual", manual_percent=20,
            agg_weight=2, recurrence={"frequency": "daily"}, external_ref="X1", notes="n", owner_person_id=w.p3,
            collaborator_ids=[w.p1, w.p2], tag_ids=[w.g1, w.g2], field_values={w.fid: "ערך"},
        ),
        "update_task.everything": lambda: tasks.update_task(
            s, w.A,
            {"title": "שם חדש", "state": "completed", "current_due": "2026-08-01", "planned_start": "2026-05-01",
             "owner_person_id": w.p3, "collaborator_ids": [w.p3], "tag_ids": [w.g2], "work_type_id": w.wt,
             "field_values": {w.fid: "y"}, "project_id": w.Q, "estimated_effort_h": 9, "progress_mode": "equal_steps"},
            reason="סיבה",
        ),
        "update_task.reopen": lambda: tasks.update_task(s, w.H, {"state": "in_progress"}, reason="נפתחה"),
        "set_state.completed": lambda: tasks.set_state(s, w.B, "completed"),
        "archive_task": lambda: tasks.archive_task(s, w.A),
        "restore_task": lambda: tasks.restore_task(s, w.G),
        "restore_task.new_project": lambda: tasks.restore_task(s, w.G, new_project_id=w.Q),
        "delete_task": lambda: tasks.delete_task(s, w.F),
        "duplicate_task": lambda: tasks.duplicate_task(s, w.A, project_id=w.Q),
        "transfer_tasks": lambda: tasks.transfer_tasks(s, [w.A, w.B], w.Q),
        "transfer_tasks.out": lambda: tasks.transfer_tasks(s, [w.A, w.C], None),
        "bulk_update": lambda: tasks.bulk_update_tasks(
            s, [w.A], {"state": "in_progress", "priority_id": w.prio, "shift_due_days": 3, "add_tag_ids": [w.g3],
                       "owner_person_id": w.p2}, reason="צובר"),
        "bulk_update.three": lambda: tasks.bulk_update_tasks(
            s, [w.A, w.B, w.C], {"state": "in_progress", "priority_id": w.prio, "add_tag_ids": [w.g3]}),
        "set_owner": lambda: tasks.set_owner(s, w.A, w.p3),
        "set_owner.clear": lambda: tasks.set_owner(s, w.A, None),
        "add_member": lambda: tasks.add_member(s, w.B, w.p3, "reviewer"),
        "add_member.owner_swap": lambda: tasks.add_member(s, w.A, w.p3, "owner"),
        "remove_member": lambda: tasks.remove_member(s, w.A, w.p2, "collaborator"),
        "task.set_tags": lambda: tasks.set_tags(s, w.A, [w.g2, w.g3]),
        "task.add_tag": lambda: tasks.add_tag(s, w.A, w.g3),
        "task.remove_tag": lambda: tasks.remove_tag(s, w.A, w.g1),
        "task.add_comment": lambda: tasks.add_comment(s, w.A, "עוד הערה"),
        "task.edit_comment": lambda: tasks.edit_comment(s, w.comment, "נערכה"),
        "task.delete_comment": lambda: tasks.delete_comment(s, w.comment),
        "add_dependency": lambda: tasks.add_dependency(s, w.C, w.A, "SS", 2),
        "update_dependency": lambda: tasks.update_dependency(s, w.A, w.B, "FF", 3),
        "remove_dependency": lambda: tasks.remove_dependency(s, w.A, w.B),
        "add_step": lambda: steps.add_step(s, w.A, "חדש", description="d", weight=2, assignee_id=w.p1,
                                           start_date="2026-06-01", due_date="2026-06-09", notes="n", position=1),
        "add_steps": lambda: steps.add_steps(s, w.B, ["א", "ב", "ג"]),
        "update_step": lambda: steps.update_step(s, w.steps[1], {"name": "חדש", "weight": 3, "due_date": "2026-06-30"}),
        "set_step_state.done": lambda: steps.set_step_state(s, w.steps[1], "done"),
        "set_step_state.na": lambda: steps.set_step_state(s, w.steps[1], "na"),
        "remove_step": lambda: steps.remove_step(s, w.steps[1], reason="מיותר"),
        "restore_step": lambda: steps.restore_step(s, w.removed),
        "move_step": lambda: steps.move_step(s, w.steps[1], 1),
        "reorder_steps": lambda: steps.reorder_steps(s, w.A, list(reversed(
            [x.id for x in steps.list_steps(s.conn, w.A)]))),
        "create_project.full": lambda: projects.create_project(
            s, "חדש מלא", parent_id=w.P, summary="ס", description="ת", objectives="מ", category_id=w.cat,
            work_type_id=w.wt, subject_id=w.subj, priority_id=w.prio, state="completed", planned_start="2026-06-01",
            current_due="2026-06-30", budget_planned=10, effort_planned_h=5, progress_weighting="effort", notes="n",
            leader_person_id=w.p3, participant_ids=[w.p1, w.p2], tag_ids=[w.g1, w.g2], field_values={w.fid: "ערך"},
        ),
        "update_project.everything": lambda: projects.update_project(
            s, w.P,
            {"name": "שם אחר", "state": "completed", "current_due": "2026-09-01", "leader_person_id": w.p3,
             "participant_ids": [w.p3], "tag_ids": [w.g2], "work_type_id": w.wt, "field_values": {w.fid: "y"},
             "progress_weighting": "effort"}, reason="סיבה",
        ),
        "project.set_state": lambda: projects.set_state(s, w.S, "completed"),
        "project.set_work_type": lambda: projects.set_work_type(s, w.Q, w.wt),
        "move_project": lambda: projects.move_project(s, w.S, w.Q),
        "move_project.to_root": lambda: projects.move_project(s, w.S, None),
        "archive_project.include": lambda: projects.archive_project(s, w.P, include_descendants=True),
        "archive_project.leaf": lambda: projects.archive_project(s, w.E),
        "restore_project.include": lambda: projects.restore_project(s, w.R, include_descendants=True),
        "restore_project.new_parent": lambda: projects.restore_project(
            s, w.RS, include_descendants=True, new_parent_id=w.Q),
        "delete_project": lambda: projects.delete_project(s, w.E),
        "duplicate_project.deep": lambda: projects.duplicate_project(s, w.P, deep=True, keep_dates=True),
        "duplicate_project.shallow": lambda: projects.duplicate_project(s, w.S, name="עותק"),
        "project.set_leader": lambda: projects.set_leader(s, w.P, w.p3),
        "project.add_member": lambda: projects.add_member(s, w.Q, w.p3, "reviewer"),
        "project.remove_member": lambda: projects.remove_member(s, w.P, w.p2, "participant"),
        "project.set_tags": lambda: projects.set_tags(s, w.P, [w.g2]),
        "project.add_comment": lambda: projects.add_comment(s, w.P, "עוד"),
        "project.edit_comment": lambda: projects.edit_comment(s, w.pcomment, "נערכה"),
        "project.delete_comment": lambda: projects.delete_comment(s, w.pcomment),
        "add_relation": lambda: projects.add_relation(s, w.P, w.S, "חדש"),
        "add_relation.note": lambda: projects.add_relation(s, w.P, w.Q, "הערה אחרת"),
        "remove_relation": lambda: projects.remove_relation(s, w.P, w.Q),
        "recompute_all": (lambda: _damage(w), lambda: work_progress.recompute_all(s)),
    }
    return {k: (v if isinstance(v, tuple) else (None, v)) for k, v in ops.items()}


def test_every_compound_operation_is_atomic_at_every_write(w):
    """The N-th row write of an operation fails, for every N: nothing of the operation may remain."""
    conn = w.conn
    problems: list[str] = []
    writes_total = 0
    for name, (prepare, op) in _operations(w).items():
        _runs_clean(conn, op, prepare)
        swept, found = _sweep(conn, name, op, prepare)
        assert swept > 0, f"{name} wrote nothing: the scenario is wrong"
        writes_total += swept
        problems += found
    assert problems == [], "\n" + "\n".join(problems)
    assert writes_total > 400
    assert not conn.in_transaction


def _fail_at_top_level(conn, op, n: int):
    """Like ``_fail_at`` but with no outer transaction: the service opens (and must roll back) its own."""
    assert not conn.in_transaction
    before = db_fingerprint(conn, TABLES)
    seen = [0]

    def deny(action, *_):
        if action in WRITES:
            seen[0] += 1
            if seen[0] == n:
                return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    conn.set_authorizer(deny)
    error = None
    try:
        op()
    except Exception as exc:  # noqa: BLE001
        error = exc
    finally:
        conn.set_authorizer(None)
    return error, db_fingerprint(conn, TABLES) == before, conn.in_transaction


def test_a_failure_at_any_write_rolls_back_the_services_own_transaction_too(w):
    """Same sweep without an outer transaction: BEGIN IMMEDIATE ... ROLLBACK of the service itself. Only failing
    trials run (the number of writes comes from the nested sweep), so the world never changes."""
    conn = w.conn
    problems: list[str] = []
    for name, (prepare, op) in _operations(w).items():
        swept, _ = _sweep(conn, name, op, prepare)
        if prepare is not None:
            prepare()  # autocommitted: the damage stays, every failing trial must leave it exactly as it was
        for n in range(1, swept + 1):
            error, unchanged, open_tx = _fail_at_top_level(conn, op, n)
            if error is None:
                problems.append(f"{name}: write {n} denied but the call succeeded (and committed)")
                break
            if not unchanged or open_tx:
                problems.append(f"{name}: write {n} failed with partial state / an open transaction")
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
    assert problems == [], "\n" + "\n".join(problems)


# ------------------------------------------------------------------------------------------------ read-only sweep

_ARGUMENTS = {
    "task_id": 1, "project_id": 1, "step_id": 1, "comment_id": 1, "person_id": 1, "predecessor_id": 1,
    "successor_id": 2, "related_id": 2, "tag_id": 1, "entity_id": 1, "title": "x", "name": "x", "body": "x",
    "state": "completed", "role": "collaborator", "kind": "task", "changes": {}, "task_ids": [1], "tag_ids": [1],
    "person_ids": [1], "names": ["x"], "ordered_ids": [1], "position": 1, "new_parent_id": None, "parent_id": None,
    "work_type_id": None, "project_ids": [1], "note": None, "reason": None, "operation": "x", "table": "task",
    "values": {}, "row": None, "source": None, "fresh": None, "plan": None, "extra": None, "batch_uid": None,
}
_PUBLIC_COMMON = (
    "add_comment", "add_member", "add_tag", "delete_comment", "edit_comment", "remove_member", "remove_tag",
    "set_role_members", "set_single", "set_tags", "record", "insert_row",
)


def _mutators():
    found = []
    for module in (tasks, steps, projects, work_progress, work_common):
        for name, func in inspect.getmembers(module, inspect.isfunction):
            if func.__module__ != module.__name__ or name.startswith("_"):
                continue
            parameters = list(inspect.signature(func).parameters.values())
            if not parameters or parameters[0].name != "session":
                continue
            if module is work_common and name not in _PUBLIC_COMMON:
                continue
            if name == "clone_task":  # internal building block: takes a Row of an existing task
                continue
            found.append((f"{module.__name__.rsplit('.', 1)[-1]}.{name}", func))
    return found


@pytest.mark.parametrize("name, func", _mutators(), ids=lambda v: v if isinstance(v, str) else "")
def test_every_public_mutator_refuses_a_read_only_session_before_anything_else(ro_session, name, func):
    """Introspection: no list of functions to forget to update. ``ReadOnlyWorkspace`` must win over every other
    refusal (bad ids, bad values), and the file, its folder and the audit log stay untouched."""
    import os

    folder = os.path.dirname(ro_session.path)
    listing = sorted(os.listdir(folder))
    digest = file_sha256(ro_session.path)
    kwargs = {}
    for parameter in list(inspect.signature(func).parameters.values())[1:]:
        if parameter.default is inspect.Parameter.empty:
            kwargs[parameter.name] = _ARGUMENTS[parameter.name]
    with pytest.raises(ReadOnlyWorkspace):
        func(ro_session, **kwargs)
    assert file_sha256(ro_session.path) == digest
    assert sorted(os.listdir(folder)) == listing  # no journal, no lock file, no partial copy


def test_mutator_discovery_is_not_vacuous():
    names = {n for n, _ in _mutators()}
    assert len(names) > 60
    assert {"tasks.create_task", "steps.move_step", "projects.restore_project", "work_progress.recompute_all",
            "work_common.set_single"} <= names


def test_reads_work_on_a_read_only_session_and_write_nothing(ro_session):
    conn = ro_session.conn
    digest = file_sha256(ro_session.path)
    assert tasks.list_tasks(conn) == [] and projects.list_projects(conn) == [] and projects.project_tree(conn) == []
    assert tasks.preview_bulk_update(conn, [1], {"state": "completed"})[0].skip_code == "entity_not_found"
    assert work_progress.check_caches(conn) == []
    assert tasks.count_tasks(conn) == 0 and projects.count_projects(conn) == 0
    with pytest.raises(ValidationError):
        history.entity_history(conn, "task", 1)
    assert file_sha256(ro_session.path) == digest


# ------------------------------------------------------------------------------------------------ audit completeness

_PRIMARY_KEYS = {
    "task": ("id",), "project": ("id",), "step": ("id",), "task_member": ("task_id", "person_id", "role"),
    "project_member": ("project_id", "person_id", "role"), "task_tag": ("task_id", "tag_id"),
    "project_tag": ("project_id", "tag_id"), "task_dependency": ("predecessor_id", "successor_id"),
    "project_relation": ("project_id", "related_id"), "comment": ("id",),
    "task_field_value": ("task_id", "field_id"), "project_field_value": ("project_id", "field_id"),
    "task_field_choice": ("task_id", "field_id", "choice_id"),
    "project_field_choice": ("project_id", "field_id", "choice_id"),
}
# bookkeeping columns that no audit row is expected to mention
_QUIET = {"updated_at", "sort_order", "position", "progress_pct", "progress_num", "progress_den", "progress_basis_txt",
          "progress_partial", "edited_at"}


def _snapshot(conn) -> dict[str, dict[tuple, dict]]:
    out: dict[str, dict[tuple, dict]] = {}
    for table, keys in _PRIMARY_KEYS.items():
        rows = {}
        for r in conn.execute("SELECT * FROM " + table):  # noqa: S608
            rows[tuple(r[k] for k in keys)] = dict(r)
        out[table] = rows
    return out


def _audit_gaps(before, after, new_audit, new_deadlines) -> list[str]:
    """What changed in the data without a matching audit row (a list of readable gaps)."""
    gaps: list[str] = []
    by_entity: dict[tuple[str, int], list] = {}
    for r in new_audit:
        by_entity.setdefault((r["entity_kind"], r["entity_id"]), []).append(r)

    def ops(kind, entity_id):
        return {r["operation"] for r in by_entity.get((kind, entity_id), [])}

    def keys(kind, entity_id):
        found: set[str] = set()
        for r in by_entity.get((kind, entity_id), []):
            found |= set(audit_changes(r))
        return found

    dated = {(r["entity_kind"], r["entity_id"], r["field"]) for r in new_deadlines}
    for kind, id_column in (("task", "task_id"), ("project", "project_id")):
        old, new = before[kind], after[kind]
        for (item,), row in new.items():
            if (item,) not in old:
                if not ops(kind, item) & {f"{kind}_created", f"{kind}_duplicated"}:
                    gaps.append(f"{kind} {item} created without a creation audit row")
                continue
            for column, value in row.items():
                if column in _QUIET or column.endswith("_norm") or value == old[(item,)][column]:
                    continue
                if column not in keys(kind, item) and (kind, item, column) not in dated:
                    gaps.append(f"{kind} {item}: {column} {old[(item,)][column]!r} -> {value!r} is in no audit row")
        for (item,) in old:
            if (item,) not in new and f"{kind}_deleted" not in ops(kind, item):
                gaps.append(f"{kind} {item} deleted without an audit row")
        gone = {i for (i,) in old if (i,) not in new}
        born = {i for (i,) in new if (i,) not in old}
        for table, allowed in (
            (f"{kind}_member", {f"{kind}_owner_changed", f"{kind}_leader_changed", f"{kind}_members_changed"}),
            (f"{kind}_tag", {f"{kind}_tags_changed"}),
            (f"{kind}_field_value", {"field_values_set"}),
            (f"{kind}_field_choice", {"field_values_set"}),
        ):
            changed = {k[0] for k in set(before[table]) ^ set(after[table])}
            changed |= {k[0] for k in before[table] if k in after[table] and before[table][k] != after[table][k]}
            for item in changed - gone - born:
                if not ops(kind, item) & (allowed | {f"{kind}_created"}):
                    gaps.append(f"{table} of {kind} {item} changed with audit {sorted(ops(kind, item))}")
    for table, kind, ends in (("task_dependency", "task", ("predecessor_id", "successor_id")),
                              ("project_relation", "project", ("project_id", "related_id"))):
        for key in set(before[table]) ^ set(after[table]):
            for item in key[:2]:
                existing = after[kind] if (item,) in after[kind] and (item,) in before[kind] else {}
                if existing and not any(o.startswith(f"{kind}_{'dependency' if kind == 'task' else 'relation'}")
                                        for o in ops(kind, item)):
                    gaps.append(f"{table} {key} changed but {kind} {item} has no audit row for it")
    for key in set(before["comment"]) ^ set(after["comment"]):
        row = (after["comment"].get(key) or before["comment"].get(key))
        kind, item = row["entity_kind"], row["entity_id"]
        if (item,) in after[kind] and not any(o.startswith("comment_") for o in ops(kind, item)):
            gaps.append(f"comment {key} changed but {kind} {item} has no comment audit row")
    for key, row in after["comment"].items():
        if key in before["comment"] and row != before["comment"][key]:
            if not any(o.startswith("comment_") for o in ops(row["entity_kind"], row["entity_id"])):
                gaps.append(f"comment {key} edited without an audit row")
    # steps: every changed meaningful column is named in an audit row of the task
    for key, row in after["step"].items():
        old_row = before["step"].get(key)
        task_id = row["task_id"]
        if (task_id,) not in before["task"]:
            continue
        if old_row is None:
            if not any(o.startswith("step") or o.endswith("_duplicated") for o in ops("task", task_id)):
                gaps.append(f"step {key} created without a step audit row")
            continue
        for column in ("name", "description", "weight", "assignee_id", "start_date", "due_date", "notes",
                       "stage_key", "state", "fraction", "removed_at"):
            if row[column] != old_row[column]:
                named = keys("task", task_id) | ops("task", task_id)
                if column == "removed_at":
                    ok = bool(named & {"step_removed", "step_restored"})
                else:
                    ok = column in named
                if not ok:
                    gaps.append(f"step {key} {column}: {old_row[column]!r} -> {row[column]!r} is in no audit row")
    return gaps


def test_every_data_change_of_every_operation_has_a_matching_audit_row(w):
    conn = w.conn
    problems: list[str] = []
    for name, (prepare, op) in _operations(w).items():
        if prepare is not None:
            continue
        conn.execute("BEGIN IMMEDIATE")
        try:
            before = _snapshot(conn)
            mark_audit = conn.execute("SELECT COALESCE(MAX(id), 0) FROM audit_log").fetchone()[0]
            mark_deadline = conn.execute("SELECT COALESCE(MAX(id), 0) FROM deadline_history").fetchone()[0]
            op()
            after = _snapshot(conn)
            new_audit = conn.execute("SELECT * FROM audit_log WHERE id > ?", (mark_audit,)).fetchall()
            new_deadlines = conn.execute("SELECT * FROM deadline_history WHERE id > ?", (mark_deadline,)).fetchall()
            problems += [f"{name}: {gap}" for gap in _audit_gaps(before, after, new_audit, new_deadlines)]
        finally:
            conn.execute("ROLLBACK")
    assert problems == [], "\n" + "\n".join(problems)


def _idempotent(w):
    s = w.s
    return {
        "update_task": lambda: tasks.update_task(s, w.A, {"title": "שם אחר", "current_due": "2026-08-01", "notes": "n"}),
        "update_task.reason_only": lambda: tasks.update_task(s, w.A, {"title": "משימה א"}, reason="סיבה"),
        "set_state": lambda: tasks.set_state(s, w.B, "in_progress", reason="r"),
        "set_state.completed": lambda: tasks.set_state(s, w.B, "completed"),
        "archive_task": lambda: tasks.archive_task(s, w.D),
        "restore_task": lambda: tasks.restore_task(s, w.A),
        "transfer_same_project": lambda: tasks.transfer_tasks(s, [w.A, w.B], w.P),
        "bulk_noop": lambda: tasks.bulk_update_tasks(s, [w.A, w.B], {"state": "in_progress"}),
        "set_owner": lambda: tasks.set_owner(s, w.A, w.p3),
        "add_member": lambda: tasks.add_member(s, w.A, w.p3, "reviewer"),
        "remove_member_absent": lambda: tasks.remove_member(s, w.A, w.p3, "observer"),
        "set_tags": lambda: tasks.set_tags(s, w.A, [w.g2]),
        "add_tag": lambda: tasks.add_tag(s, w.A, w.g3),
        "remove_tag": lambda: tasks.remove_tag(s, w.A, w.g1),
        "edit_comment": lambda: tasks.edit_comment(s, w.comment, "טקסט חדש"),
        "update_dependency": lambda: tasks.update_dependency(s, w.A, w.B, "SS", 1),
        "remove_dependency": lambda: tasks.remove_dependency(s, w.A, w.B),
        "update_step": lambda: steps.update_step(s, w.steps[0], {"name": "אחר", "weight": 2}),
        "set_step_state": lambda: steps.set_step_state(s, w.steps[1], "done"),
        "set_step_state.na": lambda: steps.set_step_state(s, w.steps[1], "na"),
        "remove_step": lambda: steps.remove_step(s, w.steps[0]),
        "restore_step": lambda: steps.restore_step(s, w.removed),
        "move_step": lambda: steps.move_step(s, w.steps[1], 1),
        "reorder_steps": lambda: steps.reorder_steps(s, w.B, list(reversed(w.stepsB))),
        "update_project": lambda: projects.update_project(s, w.Q, {"name": "שם", "current_due": "2026-09-01"}),
        "project.set_state": lambda: projects.set_state(s, w.Q, "in_progress"),
        "move_project": lambda: projects.move_project(s, w.S, w.Q),
        "archive_project": lambda: projects.archive_project(s, w.E),
        "restore_project": lambda: projects.restore_project(s, w.R, include_descendants=True),
        "set_leader": lambda: projects.set_leader(s, w.P, w.p3),
        "project.set_tags": lambda: projects.set_tags(s, w.P, [w.g2]),
        "add_relation": lambda: projects.add_relation(s, w.P, w.Q, "הערה"),
        "remove_relation": lambda: projects.remove_relation(s, w.P, w.Q),
        "project.edit_comment": lambda: projects.edit_comment(s, w.pcomment, "חדש"),
        "recompute_all": lambda: work_progress.recompute_all(s),
        "refresh_tasks": lambda: work_progress.refresh_tasks(s, [w.A, w.B, w.C]),
        "refresh_projects": lambda: work_progress.refresh_projects(s, [w.P, w.S, w.Q]),
    }


def test_repeating_an_operation_writes_nothing_at_all(w):
    """No phantom audit rows, no ``updated_at`` bumps, no history noise when the second call changes nothing."""
    conn = w.conn
    problems: list[str] = []
    for name, op in _idempotent(w).items():
        op()
        first = db_fingerprint(conn, TABLES)
        op()
        if db_fingerprint(conn, TABLES) != first:
            problems.append(name)
    assert problems == [], problems


# ------------------------------------------------------------------------------------------------ caches vs recomputation


def _history_trails_cache(conn) -> list[str]:
    """An item that has progress history must have its CURRENT figure as the last history row: a cache change
    that skips the history would make the timeline lie."""
    bad: list[str] = []
    for kind in ("task", "project"):
        for r in conn.execute(
            "SELECT e.id, e.progress_pct, e.progress_basis_txt, "
            "(SELECT percent FROM progress_history h WHERE h.entity_kind = ? AND h.entity_id = e.id ORDER BY h.id DESC LIMIT 1) AS hp, "
            "(SELECT basis FROM progress_history h WHERE h.entity_kind = ? AND h.entity_id = e.id ORDER BY h.id DESC LIMIT 1) AS hb, "
            "(SELECT COUNT(*) FROM progress_history h WHERE h.entity_kind = ? AND h.entity_id = e.id) AS n "
            "FROM " + kind + " e",  # noqa: S608
            (kind, kind, kind),
        ):
            if r["n"] and (r["hp"] != r["progress_pct"] or r["hb"] != r["progress_basis_txt"]):
                bad.append(f"{kind} {r['id']}: cache {r['progress_pct']}/{r['progress_basis_txt']} "
                           f"vs last history {r['hp']}/{r['hb']}")
    return bad


def _wide_walk(session, rng: random.Random, rounds: int, log: list[str]) -> None:
    conn = session.conn
    s = session
    roots = [project(s, f"שורש {i}") for i in range(2)]
    subs = [project(s, f"ענף {i}", parent_id=roots[i % 2]) for i in range(3)]
    people_ids = [person(s) for _ in range(2)]
    for _ in range(5):
        task(s, project_id=rng.choice(roots + subs))

    def live_tasks():
        return [r[0] for r in conn.execute("SELECT id FROM task WHERE archived_at IS NULL")]

    def all_projects():
        return [r[0] for r in conn.execute("SELECT id FROM project")]

    def live_projects():
        return [r[0] for r in conn.execute("SELECT id FROM project WHERE archived_at IS NULL")]

    def any_steps(removed=None):
        sql = "SELECT id FROM step"
        if removed is not None:
            sql += " WHERE removed_at IS " + ("NOT NULL" if removed else "NULL")
        return [r[0] for r in conn.execute(sql)]

    def pick(items):
        return rng.choice(items) if items else None

    actions = {
        "create_task": lambda: tasks.create_task(
            s, "חדשה", project_id=pick([None, *live_projects()]), state=rng.choice([None, "completed", "cancelled"]),
            estimated_effort_h=rng.choice([None, 1.0, 8.0]), progress_mode=rng.choice([None, "weighted_steps", "manual"]),
            manual_percent=None),
        "create_project": lambda: projects.create_project(
            s, f"חדש {rng.random()}", parent_id=pick([None, *live_projects()]),
            progress_weighting=rng.choice(["equal_tasks", "effort", "custom", "equal_subprojects"]),
            progress_basis=rng.choice(["tasks", "tasks", "stages"])),
        "duplicate_task": lambda: tasks.duplicate_task(s, pick(live_tasks()), project_id=pick([None, *live_projects()])),
        "duplicate_project": lambda: projects.duplicate_project(s, pick(all_projects()), deep=rng.random() < 0.7),
        "move_project": lambda: projects.move_project(s, pick(live_projects()), pick([None, *live_projects()])),
        "archive_project": lambda: projects.archive_project(s, pick(live_projects()), include_descendants=rng.random() < 0.7),
        "restore_project": lambda: projects.restore_project(
            s, pick([r[0] for r in conn.execute("SELECT id FROM project WHERE archived_at IS NOT NULL")]),
            include_descendants=rng.random() < 0.7, new_parent_id=rng.choice([work_common.KEEP, None])),
        "archive_task": lambda: tasks.archive_task(s, pick(live_tasks())),
        "restore_task": lambda: tasks.restore_task(
            s, pick([r[0] for r in conn.execute("SELECT id FROM task WHERE archived_at IS NOT NULL")]),
            new_project_id=rng.choice([work_common.KEEP, None])),
        "transfer": lambda: tasks.transfer_tasks(s, rng.sample(live_tasks(), min(2, len(live_tasks()))), pick([None, *live_projects()])),
        "bulk": lambda: tasks.bulk_update_tasks(
            s, rng.sample(live_tasks(), min(3, len(live_tasks()))),
            rng.choice([{"state": "completed"}, {"project_id": pick(live_projects())}, {"state": "cancelled"}]),
            skip_blocked=True),
        "update_task": lambda: tasks.update_task(s, pick(live_tasks()), rng.choice([
            {"progress_mode": "manual", "manual_percent": rng.choice([0, 40, 100])},
            {"progress_mode": rng.choice(["auto", "binary", "equal_steps", "weighted_steps"])},
            {"estimated_effort_h": rng.choice([None, 2.0, 6.0]), "agg_weight": rng.choice([None, 1.0, 5.0])},
            {"state": rng.choice(["not_started", "in_progress", "completed", "cancelled", "blocked"])},
            {"project_id": pick([None, *live_projects()])},
        ])),
        "update_project": lambda: projects.update_project(s, pick(live_projects()), rng.choice([
            {"state": rng.choice(["not_started", "in_progress", "completed", "cancelled"])},
            {"progress_weighting": rng.choice(["equal_tasks", "effort", "custom", "equal_subprojects"])},
            {"progress_basis": rng.choice(["tasks", "stages"])},
        ])),
        "add_step": lambda: steps.add_step(s, pick(live_tasks()), "צעד", weight=rng.choice([None, 1.0, 3.0]),
                                           position=rng.choice([None, 1])),
        "step_state": lambda: steps.set_step_state(
            s, pick(any_steps(False)), *rng.choice([("done",), ("open",), ("na",)]),
        ),
        "step_fraction": lambda: steps.set_step_state(s, pick(any_steps(False)), "open", fraction=rng.choice([0.25, 0.5])),
        "step_weight": lambda: steps.update_step(s, pick(any_steps(False)), {"weight": rng.choice([None, 2.0, 7.0])}),
        "remove_step": lambda: steps.remove_step(s, pick(any_steps(False))),
        "restore_step": lambda: steps.restore_step(s, pick(any_steps(True))),
        "delete_task": lambda: tasks.delete_task(s, pick([r[0] for r in conn.execute("SELECT id FROM task")])),
        "delete_project": lambda: projects.delete_project(s, pick(all_projects())),
        "owner": lambda: tasks.set_owner(s, pick(live_tasks()), pick(people_ids)),
    }
    names = sorted(actions)
    for _ in range(rounds):
        name = rng.choice(names)
        before = db_fingerprint(conn, TABLES)
        try:
            actions[name]()
            log.append(name)
        except ValidationError:
            log.append(name + "!")
            assert db_fingerprint(conn, TABLES) == before, f"{name} was refused but wrote something"
        except TypeError:
            log.append(name + "?")  # a picked item did not exist (pick returned None): not a service failure
            assert db_fingerprint(conn, TABLES) == before
        mismatches = work_progress.check_caches(conn)
        assert mismatches == [], (name, mismatches[:3])
        assert _history_trails_cache(conn) == [], (name, _history_trails_cache(conn)[:3])
        assert not conn.in_transaction


@pytest.mark.parametrize("seed", range(8))
def test_caches_equal_a_fresh_computation_and_history_trails_them_after_a_wide_random_walk(session, seed):
    log: list[str] = []
    _wide_walk(session, random.Random(1000 + seed), 70, log)
    done = {x for x in log if not x.endswith(("!", "?"))}
    assert len(done) >= 12, sorted(done)
    assert conn_integrity(session.conn)


def conn_integrity(conn) -> bool:
    return (
        conn.execute("PRAGMA foreign_key_check").fetchall() == []
        and conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    )


# ------------------------------------------------------------------------------------------------ DB-level bypass

_TAMPER = {
    # a cache column written by hand
    "task.progress_pct": "UPDATE task SET progress_pct = 77 WHERE id = {A}",
    "task.progress_num": "UPDATE task SET progress_num = 5 WHERE id = {A}",
    "task.progress_den": "UPDATE task SET progress_den = 9 WHERE id = {A}",
    "task.progress_basis_txt": "UPDATE task SET progress_basis_txt = 'manual' WHERE id = {A}",
    "task.progress_partial": "UPDATE task SET progress_partial = 1 WHERE id = {A}",
    "project.progress_pct": "UPDATE project SET progress_pct = 11 WHERE id = {P}",
    "project.progress_num": "UPDATE project SET progress_num = 44 WHERE id = {P}",
    "project.progress_den": "UPDATE project SET progress_den = 44 WHERE id = {P}",
    "project.progress_basis_txt": "UPDATE project SET progress_basis_txt = 'stages' WHERE id = {P}",
    # the data a cache depends on, changed behind the services' back
    "step.state": "UPDATE step SET state = 'done', fraction = 1 WHERE id = {s2}",
    "step.weight": "UPDATE task SET progress_mode = 'weighted_steps' WHERE id = {A}",
    "step.removed": "UPDATE step SET removed_at = '2026-01-01T00:00:00Z' WHERE id = {s2}",
    "step.deleted": "DELETE FROM step WHERE id = {s2}",
    "step.na": "UPDATE step SET state = 'na' WHERE id = {s2}",
    "task.state": "UPDATE task SET state = 'cancelled' WHERE id = {B}",
    "task.mode": "UPDATE task SET progress_mode = 'manual', manual_percent = 90 WHERE id = {B}",
    "task.archived": "UPDATE task SET archived_at = '2026-01-01T00:00:00Z' WHERE id = {B}",
    "task.effort": "UPDATE project SET progress_weighting = 'effort' WHERE id = {P}",
    "task.project": "UPDATE task SET project_id = {Q} WHERE id = {B}",
    "task.deleted": "DELETE FROM task WHERE id = {D}",
    "project.state": "UPDATE project SET state = 'cancelled' WHERE id = {S}",
    "project.basis": "UPDATE project SET progress_basis = 'stages' WHERE id = {P}",
    "project.weighting": "UPDATE project SET progress_weighting = 'custom' WHERE id = {P}",
    "project.parent": "UPDATE project SET parent_id = {Q} WHERE id = {S}",
    "project.archived": "UPDATE project SET archived_at = '2026-01-01T00:00:00Z' WHERE id = {S}",
}


@pytest.mark.parametrize("name", sorted(_TAMPER))
def test_a_write_that_bypasses_the_services_is_detected_and_repaired(w, name):
    """``check_caches`` is the audit of the cache invariant: every kind of stale cache must be visible to it, and
    ``recompute_all`` must repair it (once; a second run finds nothing to do)."""
    conn = w.conn
    # make sure the damage is not a no-op on the fixture: give task A a weight-sensitive shape first
    work_progress.recompute_all(w.s)
    assert work_progress.check_caches(conn) == []
    if name == "task.effort":
        conn.execute("UPDATE task SET estimated_effort_h = 2 WHERE id = ?", (w.A,))
    if name == "step.weight":
        conn.execute("UPDATE step SET weight = 3 WHERE id = ?", (w.steps[0],))
        work_progress.recompute_all(w.s)
    ids = {"A": w.A, "B": w.B, "D": w.D, "P": w.P, "S": w.S, "Q": w.Q, "s2": w.steps[1]}
    conn.execute(_TAMPER[name].format(**ids))
    stale = work_progress.check_caches(conn)
    assert stale, f"{name}: the damage is invisible to check_caches (or does not change any figure)"
    first = work_progress.recompute_all(w.s)
    assert first.tasks_repaired + first.projects_repaired >= len(stale)
    assert work_progress.check_caches(conn) == []
    second = work_progress.recompute_all(w.s)
    assert (second.tasks_repaired, second.projects_repaired) == (0, 0)
    notes = {r[0] for r in conn.execute("SELECT note FROM progress_history WHERE note = 'recompute'")}
    assert notes == {"recompute"}


def test_every_audit_operation_the_services_write_has_a_hebrew_label_and_renders_in_the_history(w):
    from researchmanager.i18n import has_key

    conn = w.conn
    written: set[str] = set()
    for name, (prepare, op) in _operations(w).items():
        conn.execute("BEGIN IMMEDIATE")
        try:
            mark = conn.execute("SELECT COALESCE(MAX(id), 0) FROM audit_log").fetchone()[0]
            if prepare is not None:
                prepare()
            op()
            written |= {r[0] for r in conn.execute("SELECT operation FROM audit_log WHERE id > ?", (mark,))}
            for kind in ("task", "project"):
                for (item,) in conn.execute("SELECT id FROM " + kind).fetchall():
                    for event in history.entity_history(conn, kind, item):
                        assert event.summary and event.when_text
                        assert all(isinstance(c.text, str) and c.text for c in event.changes)
        finally:
            conn.execute("ROLLBACK")
    declared = set(tasks.AUDIT_OPERATIONS) | set(steps.AUDIT_OPERATIONS) | set(projects.AUDIT_OPERATIONS)
    missing = sorted(op for op in written | declared if not has_key(f"audit.op.{op}"))
    assert missing == []
    assert len(written) > 35


# ------------------------------------------------------------------------------------------------ bulk edit contract


def _bulk_requests(w):
    return [
        {"state": "completed"},
        {"state": "in_progress", "priority_id": w.prio},
        {"shift_due_days": 5},
        {"shift_due_days": -400},
        {"current_due": "2026-12-24"},
        {"current_due": None},
        {"project_id": w.Q},
        {"project_id": w.R},  # archived: every row refused for the same task-independent reason
        {"owner_person_id": w.p3},
        {"owner_person_id": None},
        {"add_tag_ids": [w.g2, w.g3], "remove_tag_ids": [w.g1]},
        {"work_type_id": w.wt, "category_id": w.cat},
        {"status_label_id": None},
    ]


def test_the_bulk_preview_predicts_exactly_what_the_bulk_edit_does(w):
    """Preview and apply share the planner: counts and new values must agree, over every kind of change and over a
    selection that mixes live, completed, archived, dateless and unknown tasks."""
    conn, s = w.conn, w.s
    selection = [w.A, w.B, w.C, w.D, w.G, w.H, w.F, 987654]
    for request in _bulk_requests(w):
        conn.execute("BEGIN IMMEDIATE")
        try:
            preview = tasks.preview_bulk_update(conn, selection, request, today="2026-06-15")
            assert len({r.task_id for r in preview}) == len(selection)
            expected = {st: sum(1 for r in preview if r.status == st) for st in ("change", "unchanged", "skip")}
            result = tasks.bulk_update_tasks(s, selection, request, skip_blocked=True, today="2026-06-15")
            assert (result.changed, result.unchanged, result.skipped) == (
                expected["change"], expected["unchanged"], expected["skip"]), request
            for row in preview:
                if row.status != "change":
                    continue
                stored = conn.execute("SELECT * FROM task WHERE id = ?", (row.task_id,)).fetchone()
                for column, value in row.new.items():
                    if column in stored.keys() and column != "completed_at":  # noqa: SIM118  (a moment: "now")
                        assert stored[column] == value, (request, row.task_id, column)
            assert work_progress.check_caches(conn) == []
        finally:
            conn.execute("ROLLBACK")


def test_one_bulk_edit_puts_every_one_of_its_audit_rows_under_the_batch_id(w):
    """The documented grouping: all audit rows of one bulk edit share ``batch_uid`` (the custom-field defaults a work
    type change fills in included)."""
    worktypes.create_field(w.s, w.wt, "מספר", "number", default=7)
    mark = w.conn.execute("SELECT MAX(id) FROM audit_log").fetchone()[0]
    result = tasks.bulk_update_tasks(w.s, [w.B, w.C], {"work_type_id": w.wt, "state": "in_progress"})
    assert result.changed == 2 and result.batch_uid
    rows = w.conn.execute("SELECT operation, batch_uid FROM audit_log WHERE id > ?", (mark,)).fetchall()
    assert {r["operation"] for r in rows} >= {"task_state_changed", "task_updated", "field_values_set"}
    stray = [r["operation"] for r in rows if r["batch_uid"] != result.batch_uid]
    assert stray == [], f"audit rows outside the batch: {stray}"


# ------------------------------------------------------------------------------------------------ reads: paging, counts, N+1


_CROWDS = itertools.count(1)


def _crowd(session, tasks_per_project: int = 40, projects_count: int = 6, step_count: int = 2) -> list[int]:
    """Thousands of valid rows written with plain SQL (the services are exercised elsewhere), caches initialised by the
    repair function. Returns the project ids."""
    from researchmanager.core import store

    conn = session.conn
    stamp = store.now()
    pids = [project(session) for _ in range(projects_count)]
    batch = next(_CROWDS)
    conn.execute("BEGIN IMMEDIATE")
    for n in range(projects_count * tasks_per_project):
        row = conn.execute(
            "INSERT INTO task (uid, project_id, title, title_norm, state, current_due, priority_id, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, NULL, ?, ?)",
            (f"crowd{batch}_{n}", pids[n % projects_count], f"משימת נפח {n}", f"משימת נפח {n}",
             ("not_started", "in_progress", "completed")[n % 3], f"2026-0{1 + n % 9}-1{n % 9}", stamp, stamp),
        )
        for k in range(step_count):
            conn.execute(
                "INSERT INTO step (uid, task_id, name, position, state, fraction, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, 'open', 0, ?, ?)",
                (f"crowd{batch}_{n}_{k}", row.lastrowid, f"צעד {k}", k + 1, stamp, stamp),
            )
    conn.execute("COMMIT")
    work_progress.recompute_all(session)
    return pids


@pytest.mark.parametrize("order_by", ["id", "title", "due", "created", "updated", "priority", "state", "progress", "project", "status"])
@pytest.mark.parametrize("descending", [False, True])
def test_paging_is_stable_and_complete_and_the_count_matches(session, order_by, descending):
    _crowd(session, 12, 4)
    conn = session.conn
    query = tasks.TaskQuery(order_by=order_by, descending=descending)
    full = [r.id for r in tasks.list_tasks(conn, query)]
    assert len(full) == len(set(full)) == tasks.count_tasks(conn, query) == 48
    paged: list[int] = []
    for offset in range(0, 60, 7):
        page = tasks.list_tasks(conn, tasks.TaskQuery(order_by=order_by, descending=descending, limit=7, offset=offset))
        paged += [r.id for r in page]
    assert paged == full


def test_list_reads_issue_a_constant_number_of_statements_whatever_the_row_count(session):
    """No N+1: the statements a list read runs do not grow with the number of rows (or of projects)."""
    conn = session.conn

    def statements(call) -> int:
        seen: list[str] = []
        conn.set_trace_callback(lambda sql: seen.append(sql) if not sql.startswith(("SAVEPOINT", "RELEASE")) else None)
        try:
            call()
        finally:
            conn.set_trace_callback(None)
        return len(seen)

    def measure() -> dict[str, int]:
        pid = conn.execute("SELECT MIN(id) FROM project").fetchone()[0]
        tid = conn.execute("SELECT MIN(id) FROM task").fetchone()[0]
        return {
            "list_tasks": statements(lambda: tasks.list_tasks(conn)),
            "list_tasks.text": statements(lambda: tasks.list_tasks(conn, tasks.TaskQuery(text="משימת נפח", limit=100))),
            "list_projects": statements(lambda: projects.list_projects(conn)),
            "project_tree": statements(lambda: projects.project_tree(conn)),
            "check_caches": statements(lambda: work_progress.check_caches(conn)),
            "project_progress": statements(lambda: work_progress.project_progress(conn, pid)),
            "get_task": statements(lambda: tasks.get_task(conn, tid)),
            "task_history": statements(lambda: history.entity_history(conn, "task", tid)),
            "project_history": statements(lambda: history.entity_history(conn, "project", pid)),
        }

    _crowd(session, 3, 2)
    small = measure()
    for i in range(30):  # a larger tree: many more projects, tasks, steps, people, tags
        parent = project(session, f"עוד {i}")
        sub = project(session, f"תת {i}", parent_id=parent)
        task(session, project_id=sub, owner_person_id=person(session), tag_ids=[tag(session)])
    _crowd(session, 60, 8)
    big = measure()
    # The only legitimate growth is one more batch of IN (...) queries per extra 400 ids (work_progress._CHUNK);
    # a per-row query would add hundreds of statements for ~500 tasks.
    rows_now = tasks.count_tasks(conn)
    extra_batches = -(-rows_now // 400) - 1
    allowance = 2 + 8 * extra_batches
    assert rows_now > 400 and extra_batches >= 1
    assert {k: v for k, v in big.items() if v > small[k] + allowance} == {}, (small, big, allowance)
    assert max(big.values()) < 60


def test_two_thousand_tasks_list_search_and_verify_quickly(session):
    import time

    pids = _crowd(session, 334, 6, step_count=2)  # 2004 tasks, 4008 steps
    conn = session.conn
    assert tasks.count_tasks(conn) == 2004
    started = time.perf_counter()
    rows = tasks.list_tasks(conn)
    assert len(rows) == 2004 and time.perf_counter() - started < 3.0
    started = time.perf_counter()
    found = tasks.list_tasks(conn, tasks.TaskQuery(text="נפח 1999"))
    assert [r.title for r in found] == ["משימת נפח 1999"] and time.perf_counter() - started < 1.0
    started = time.perf_counter()
    assert work_progress.check_caches(conn) == []
    assert time.perf_counter() - started < 3.0
    started = time.perf_counter()
    result = tasks.bulk_update_tasks(session, [r.id for r in rows[:600]], {"priority_id": priority(session)}, skip_blocked=True)
    assert result.changed == 600 and time.perf_counter() - started < 10.0
    started = time.perf_counter()
    projects.archive_project(session, pids[0], include_descendants=True)
    projects.restore_project(session, pids[0], include_descendants=True)
    assert time.perf_counter() - started < 6.0
    assert work_progress.check_caches(conn) == []


# ------------------------------------------------------------------------------------------------ step order


def _live_step_ids(conn, task_id: int) -> list[int]:
    return [
        r[0]
        for r in conn.execute(
            "SELECT id FROM step WHERE task_id = ? AND removed_at IS NULL ORDER BY position, id", (task_id,)
        )
    ]


def test_move_step_with_equal_names_tells_the_truth_and_leaves_a_trail(session):
    """Two steps may share a name. Moving one across the other changes the order, so ``move_step`` must say so and
    audit it; it compares the NAME lists, finds them equal, returns ``False`` from inside the transaction and so
    commits the renumbering silently: a changed order, no ``steps_reordered`` row, and an answer that denies it."""
    t = task(session)
    first = steps.add_step(session, t, "בדיקה")
    second = steps.add_step(session, t, "בדיקה")
    last = steps.add_step(session, t, "סיכום")
    conn = session.conn
    assert _live_step_ids(conn, t) == [first, second, last]
    before = db_fingerprint(conn)
    returned = steps.move_step(session, first, 2)
    order_changed = _live_step_ids(conn, t) != [first, second, last]
    assert order_changed, "fixture: moving the first step to position 2 must change the order"
    assert returned is True, "move_step answered False although it reordered the steps (and committed it)"
    assert audit_rows(conn, "task", t, "steps_reordered"), "a committed reorder left no audit row"
    assert db_fingerprint(conn) != before


def test_a_false_answer_from_a_step_mutator_means_nothing_was_written(session):
    """The documented contract of the boolean mutators: ``False`` is 'already so'. Whatever they answer, a ``False``
    must leave the file untouched (checked here on the equal-name layouts where a name comparison is fooled)."""
    t = task(session)
    ids = [steps.add_step(session, t, name) for name in ("א", "א", "ב", "א")]
    conn = session.conn
    for step_id in ids:
        for position in (1, 2, 3, 4, 9):
            before = (db_fingerprint(conn), _live_step_ids(conn, t))
            answer = steps.move_step(session, step_id, position)
            if answer is False:
                assert (db_fingerprint(conn), _live_step_ids(conn, t)) == before, (step_id, position)


# ------------------------------------------------------------------------------------------------ restore


def test_restore_with_descendants_does_not_revive_what_was_archived_separately_on_a_coarse_clock(
    session, monkeypatch
):
    """``restore_project(include_descendants=True)`` documents that 'anything archived separately stays archived',
    and finds the items to revive by comparing archive TIMESTAMPS. When two archive calls get the same stamp (a
    coarse clock tick, or a scripted caller) the separately archived task is revived with the batch."""
    fake_clock(monkeypatch, step=0)
    p = project(session)
    kept = task(session, project_id=p)
    other = task(session, project_id=p)
    tasks.archive_task(session, kept)  # archived on its own, earlier
    projects.archive_project(session, p, include_descendants=True)  # the batch
    assert session.conn.execute("SELECT archived_at FROM task WHERE id = ?", (kept,)).fetchone()[0] is not None
    result = projects.restore_project(session, p, include_descendants=True)
    state = {
        r[0]: r[1] for r in session.conn.execute("SELECT id, archived_at FROM task WHERE id IN (?, ?)", (kept, other))
    }
    assert state[other] is None and result.tasks >= 1
    assert state[kept] is not None, "a task archived on its own was restored together with the project"


def test_restore_with_descendants_brings_back_exactly_the_batch_on_a_normal_clock(session, monkeypatch):
    """The same scenario with a ticking clock behaves as documented (the control of the test above)."""
    fake_clock(monkeypatch, step=1.0)
    p = project(session)
    sub = project(session, parent_id=p)
    kept = task(session, project_id=p)
    inside = task(session, project_id=sub)
    tasks.archive_task(session, kept)
    projects.archive_project(session, p, include_descendants=True)
    assert projects.restore_project(session, p, include_descendants=True) == projects.ArchiveResult(2, 1)
    live = {r[0]: r[1] for r in session.conn.execute("SELECT id, archived_at FROM task")}
    assert live[inside] is None and live[kept] is not None
    assert work_progress.check_caches(session.conn) == []
