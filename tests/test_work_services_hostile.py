"""Hostile input to every task / step / project service: a bad value is a ``ValidationError`` (Hebrew message), never a
raw ``sqlite3`` error or an uncontrolled Python exception, and a refused call writes nothing at all.

Each call below is made once per hostile value, with every OTHER argument valid, against a small populated workspace.
"""

from __future__ import annotations

import math
from types import SimpleNamespace

import pytest
from helpers_work import (
    add_steps,
    assert_caches_fresh,
    category,
    db_fingerprint,
    person,
    priority,
    project,
    tag,
    task,
    work_type,
)

from researchmanager.core import history, projects, steps, tasks, work_progress
from researchmanager.errors import RMError, ValidationError

HOSTILE: list[object] = [
    None, "", "x", "\ud800", "a\x00b", "2026-02-30", True, 0, -1, 2**63, 2**70, 0.5, math.nan, math.inf,
    [], [1, "a"], [2**70], {"x": 1}, b"bytes", object(),
    "   ", "\u202e\u200f", "א" * 5000, "2026-13-01", "2026-06-15T10:00", -(2**63) - 1, -math.inf, [None], (1, 2), {1, 2},
    "1; DROP TABLE task", "%", "_", "\\",
]
# every table the services write to (the seed's template tables are large and never touched here)
TOUCHED = (
    "task", "project", "step", "task_member", "project_member", "task_tag", "project_tag", "comment", "task_dependency",
    "project_relation", "audit_log", "deadline_history", "progress_history", "person", "tag", "category", "subject",
    "priority_level", "status_label", "work_type", "task_field_value", "project_field_value", "task_field_choice",
    "project_field_choice", "deadline_policy",
)


class WriteWatch:
    """Tells whether the touched tables differ from the last look. ``total_changes`` counts every row any statement
    (trigger work and rolled-back work included) wrote, so an unchanged counter proves nothing changed and saves the
    full fingerprint compare; a moved counter is settled by comparing the real content."""

    def __init__(self, conn) -> None:
        self.conn = conn
        self.fingerprint = db_fingerprint(conn, TOUCHED)
        self.counter = conn.total_changes

    def changed(self) -> bool:
        if self.conn.total_changes == self.counter:
            return False
        self.counter = self.conn.total_changes
        fresh = db_fingerprint(self.conn, TOUCHED)
        differs, self.fingerprint = fresh != self.fingerprint, fresh
        return differs


@pytest.fixture
def ctx(session):
    world = SimpleNamespace(session=session, conn=session.conn)
    world.pid, world.other = project(session, "ראשי"), project(session, "אחר")
    world.sub = project(session, "תת", parent_id=world.pid)
    world.tid, world.tid2 = task(session, "מטרה", project_id=world.pid), task(session, "שנייה", project_id=world.pid)
    world.person, world.tag, world.cat = person(session), tag(session), category(session)
    world.wtype, world.prio = work_type(session), priority(session)
    world.steps = add_steps(session, world.tid, 3, done=1)
    world.comment = tasks.add_comment(session, world.tid, "הערה")
    world.pcomment = projects.add_comment(session, world.pid, "הערה")
    tasks.add_dependency(session, world.tid2, world.tid)
    return world


def calls(w):
    """``(name, factory)``: ``factory(v)`` is a zero-argument call with the hostile value in one argument."""
    s = w.session
    editable_task = sorted(tasks.TASK_EDITABLE | {"owner_person_id", "collaborator_ids", "tag_ids", "field_values", "recurrence"})
    editable_project = sorted(projects.PROJECT_EDITABLE | {"leader_person_id", "participant_ids", "tag_ids", "field_values"})
    table: list[tuple[str, object]] = [
        ("create_task.title", lambda v: lambda: tasks.create_task(s, v)),
        ("duplicate_task.title", lambda v: lambda: tasks.duplicate_task(s, w.tid, title=v)),
        ("duplicate_task.project", lambda v: lambda: tasks.duplicate_task(s, w.tid, project_id=v)),
        ("duplicate_task.id", lambda v: lambda: tasks.duplicate_task(s, v)),
        ("set_state.id", lambda v: lambda: tasks.set_state(s, v, "in_progress")),
        ("set_state.state", lambda v: lambda: tasks.set_state(s, w.tid2, v)),
        ("archive_task", lambda v: lambda: tasks.archive_task(s, v)),
        ("restore_task.id", lambda v: lambda: tasks.restore_task(s, v)),
        ("restore_task.project", lambda v: lambda: tasks.restore_task(s, w.tid2, new_project_id=v)),
        ("delete_task", lambda v: lambda: tasks.delete_task(s, v)),
        ("transfer.ids", lambda v: lambda: tasks.transfer_tasks(s, v, w.other)),
        ("transfer.project", lambda v: lambda: tasks.transfer_tasks(s, [w.tid2], v)),
        ("bulk.ids", lambda v: lambda: tasks.bulk_update_tasks(s, v, {"priority_id": w.prio})),
        ("bulk.changes", lambda v: lambda: tasks.bulk_update_tasks(s, [w.tid2], v)),
        ("bulk.reason", lambda v: lambda: tasks.bulk_update_tasks(s, [w.tid2], {"priority_id": w.prio}, reason=v)),
        ("preview.ids", lambda v: lambda: tasks.preview_bulk_update(s.conn, v, {"priority_id": w.prio})),
        ("set_owner", lambda v: lambda: tasks.set_owner(s, w.tid2, v)),
        ("add_member.person", lambda v: lambda: tasks.add_member(s, w.tid2, v, "collaborator")),
        ("add_member.role", lambda v: lambda: tasks.add_member(s, w.tid2, w.person, v)),
        ("remove_member.role", lambda v: lambda: tasks.remove_member(s, w.tid2, w.person, v)),
        ("set_tags", lambda v: lambda: tasks.set_tags(s, w.tid2, v)),
        ("add_tag", lambda v: lambda: tasks.add_tag(s, w.tid2, v)),
        ("remove_tag", lambda v: lambda: tasks.remove_tag(s, w.tid2, v)),
        ("add_comment", lambda v: lambda: tasks.add_comment(s, w.tid2, v)),
        ("edit_comment.id", lambda v: lambda: tasks.edit_comment(s, v, "חדש")),
        ("edit_comment.body", lambda v: lambda: tasks.edit_comment(s, w.comment, v)),
        ("delete_comment", lambda v: lambda: tasks.delete_comment(s, v)),
        ("add_dependency.pred", lambda v: lambda: tasks.add_dependency(s, v, w.tid2)),
        ("add_dependency.kind", lambda v: lambda: tasks.add_dependency(s, w.tid, w.tid2, v)),
        ("add_dependency.lag", lambda v: lambda: tasks.add_dependency(s, w.tid, w.tid2, "SS", v)),
        ("update_dependency.kind", lambda v: lambda: tasks.update_dependency(s, w.tid2, w.tid, v)),
        ("update_dependency.lag", lambda v: lambda: tasks.update_dependency(s, w.tid2, w.tid, "FS", v)),
        ("remove_dependency", lambda v: lambda: tasks.remove_dependency(s, v, w.tid)),
        ("list_dependencies", lambda v: lambda: tasks.list_dependencies(s.conn, w.tid, v)),
        ("validate_recurrence", lambda v: lambda: tasks.validate_recurrence(v)),
        ("next_occurrences.rule", lambda v: lambda: tasks.next_occurrences(v, "2026-06-15", 3)),
        ("next_occurrences.start", lambda v: lambda: tasks.next_occurrences({"frequency": "daily"}, v, 3)),
        ("get_task", lambda v: lambda: tasks.get_task(s.conn, v)),
        ("get_task.today", lambda v: lambda: tasks.get_task(s.conn, w.tid, today=v)),
        ("step.add", lambda v: lambda: steps.add_step(s, w.tid2, v)),
        ("step.add.task", lambda v: lambda: steps.add_step(s, v, "צעד")),
        ("step.add.weight", lambda v: lambda: steps.add_step(s, w.tid2, "צעד", weight=v)),
        ("steps.add_steps", lambda v: lambda: steps.add_steps(s, w.tid2, v)),
        ("step.state.id", lambda v: lambda: steps.set_step_state(s, v, "done")),
        ("step.state.state", lambda v: lambda: steps.set_step_state(s, w.steps[1], v)),
        ("step.state.fraction", lambda v: lambda: steps.set_step_state(s, w.steps[1], "open", fraction=v)),
        ("step.remove", lambda v: lambda: steps.remove_step(s, v)),
        ("step.restore", lambda v: lambda: steps.restore_step(s, v)),
        ("step.move", lambda v: lambda: steps.move_step(s, w.steps[1], v)),
        ("step.reorder", lambda v: lambda: steps.reorder_steps(s, w.tid, v)),
        ("step.list", lambda v: lambda: steps.list_steps(s.conn, v)),
        ("step.get", lambda v: lambda: steps.get_step(s.conn, v)),
        ("create_project.name", lambda v: lambda: projects.create_project(s, v)),
        ("create_project.parent", lambda v: lambda: projects.create_project(s, "חדש", parent_id=v)),
        ("update_project.id", lambda v: lambda: projects.update_project(s, v, {"notes": "x"})),
        ("update_project.changes", lambda v: lambda: projects.update_project(s, w.other, v)),
        ("project.set_state", lambda v: lambda: projects.set_state(s, w.other, v)),
        ("project.set_work_type", lambda v: lambda: projects.set_work_type(s, w.other, v)),
        ("project.set_leader", lambda v: lambda: projects.set_leader(s, w.other, v)),
        ("project.add_member", lambda v: lambda: projects.add_member(s, w.other, w.person, v)),
        ("project.set_tags", lambda v: lambda: projects.set_tags(s, w.other, v)),
        ("project.add_comment", lambda v: lambda: projects.add_comment(s, w.other, v)),
        ("project.move.id", lambda v: lambda: projects.move_project(s, v, None)),
        ("project.move.parent", lambda v: lambda: projects.move_project(s, w.sub, v)),
        ("project.archive", lambda v: lambda: projects.archive_project(s, v)),
        ("project.restore.id", lambda v: lambda: projects.restore_project(s, v)),
        ("project.restore.parent", lambda v: lambda: projects.restore_project(s, w.other, new_parent_id=v)),
        ("project.delete", lambda v: lambda: projects.delete_project(s, v)),
        ("project.duplicate.id", lambda v: lambda: projects.duplicate_project(s, v)),
        ("project.duplicate.name", lambda v: lambda: projects.duplicate_project(s, w.sub, name=v)),
        ("project.duplicate.parent", lambda v: lambda: projects.duplicate_project(s, w.sub, parent_id=v)),
        ("project.add_relation.id", lambda v: lambda: projects.add_relation(s, v, w.other)),
        ("project.add_relation.other", lambda v: lambda: projects.add_relation(s, w.pid, v)),
        ("project.add_relation.note", lambda v: lambda: projects.add_relation(s, w.pid, w.other, v)),
        ("project.remove_relation", lambda v: lambda: projects.remove_relation(s, w.pid, v)),
        ("get_project", lambda v: lambda: projects.get_project(s.conn, v)),
        ("project_tree.root", lambda v: lambda: projects.project_tree(s.conn, root_id=v)),
        ("project_path", lambda v: lambda: projects.project_path(s.conn, v)),
        ("active_items", lambda v: lambda: projects.active_items(s.conn, v)),
        ("history.entity", lambda v: lambda: history.entity_history(s.conn, "task", v)),
        ("history.kind", lambda v: lambda: history.entity_history(s.conn, v, w.tid)),
        ("history.sources", lambda v: lambda: history.entity_history(s.conn, "task", w.tid, sources=v)),
        ("history.limit", lambda v: lambda: history.entity_history(s.conn, "task", w.tid, limit=v)),
        ("history.deadline", lambda v: lambda: history.deadline_history(s.conn, "task", w.tid, field_name=v)),
        ("progress.task", lambda v: lambda: work_progress.refresh_task(s, v)),
        ("progress.project", lambda v: lambda: work_progress.project_progress(s.conn, v)),
        ("progress.tasks", lambda v: lambda: work_progress.refresh_tasks(s, v)),
        ("progress.tasks_item", lambda v: lambda: work_progress.refresh_tasks(s, [w.tid, v])),
        ("progress.projects", lambda v: lambda: work_progress.refresh_projects(s, v)),
        ("progress.projects_item", lambda v: lambda: work_progress.refresh_projects(s, [w.pid, v])),
        ("progress.load_inputs", lambda v: lambda: work_progress.load_task_inputs(s.conn, v)),
        ("progress.load_input", lambda v: lambda: work_progress.load_task_input(s.conn, v)),
        ("progress.load_stages", lambda v: lambda: work_progress.load_stage_inputs(s.conn, v)),
        ("progress.task_of", lambda v: lambda: work_progress.task_progress_of(s.conn, v)),
        ("progress.note", lambda v: lambda: work_progress.refresh_task(s, w.tid, note=v)),
    ]
    for key in editable_task:
        table.append((f"update_task[{key}]", lambda v, key=key: lambda: tasks.update_task(s, w.tid2, {key: v})))
        table.append((f"create_task[{key}]", lambda v, key=key: lambda: tasks.create_task(s, "חדשה", **{key: v})) if key != "title" and key not in ("state",) else ("skip", None))
    for key in editable_project:
        table.append((f"update_project[{key}]", lambda v, key=key: lambda: projects.update_project(s, w.other, {key: v})))
        table.append((f"create_project[{key}]", lambda v, key=key: lambda: projects.create_project(s, "חדש", **{key: v})) if key not in ("name", "state") else ("skip", None))
    for key in ("state", "priority_id", "category_id", "project_id", "current_due", "shift_due_days", "add_tag_ids", "remove_tag_ids", "owner_person_id"):
        table.append((f"bulk[{key}]", lambda v, key=key: lambda: tasks.bulk_update_tasks(s, [w.tid2], {key: v})))
    for key in ("text", "project_id", "states", "owner_person_id", "tag_id", "due_from", "order_by", "limit", "offset", "subject_id", "today"):
        table.append((f"list_tasks[{key}]", lambda v, key=key: lambda: tasks.list_tasks(s.conn, tasks.TaskQuery(**{key: v}))))
    for key in ("text", "parent_id", "states", "leader_person_id", "under_id", "due_to", "order_by", "limit", "offset", "today"):
        table.append((f"list_projects[{key}]", lambda v, key=key: lambda: projects.list_projects(s.conn, projects.ProjectQuery(**{key: v}))))
    return [(name, factory) for name, factory in table if factory is not None]


CONTROLLED = (ValidationError, ValueError, TypeError)  # a refusal; a caller bug that is documented (unknown key, wrong shape)


def test_hostile_values_are_refused_cleanly_and_a_refusal_writes_nothing(ctx):
    s, conn = ctx.session, ctx.conn
    uncontrolled: list[str] = []
    wrong_codes: list[str] = []
    ran = refused = 0
    watch = WriteWatch(conn)
    database_changed = watch.changed

    for name, factory in calls(ctx):
        for value in HOSTILE:
            ran += 1
            try:
                factory(value)()
                database_changed()
            except RMError as exc:
                refused += 1
                assert isinstance(exc, ValidationError), (name, value, exc)
                assert exc.user_message() and "{" not in exc.user_message(), (name, repr(value)[:40], exc.code)
                assert not database_changed(), f"{name} with {value!r:.40} refused but wrote something"
            except CONTROLLED as exc:
                refused += 1
                if not isinstance(exc, ValidationError):
                    first_of_kind = f"{name}: {type(exc).__name__}"
                    if not any(u.startswith(first_of_kind) for u in wrong_codes):
                        wrong_codes.append(f"{first_of_kind} <- {value!r:.30}: {exc}")
                assert not database_changed(), f"{name} with {value!r:.40} raised {type(exc).__name__} but wrote something"
            except Exception as exc:  # noqa: BLE001 - the point of the test: nothing else may escape
                first_of_kind = f"{name}: {type(exc).__name__}"
                if not any(u.startswith(first_of_kind) for u in uncontrolled):  # one example per call and exception type
                    uncontrolled.append(f"{first_of_kind} <- {value!r:.30}: {exc}")
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
        # undo what the successful destructive calls did, so the next group starts from the same world
        for task_id in (ctx.tid, ctx.tid2):
            if conn.execute("SELECT archived_at FROM task WHERE id = ?", (task_id,)).fetchone()[0] is not None:
                tasks.restore_task(s, task_id, new_project_id=None)
        for project_id in (ctx.pid, ctx.other, ctx.sub):
            row = conn.execute("SELECT archived_at, parent_id FROM project WHERE id = ?", (project_id,)).fetchone()
            if row is not None and row[0] is not None:
                projects.restore_project(s, project_id, new_parent_id=None)
        database_changed()  # the clean-up above is not a call under test: take it as the new baseline
    assert uncontrolled == [], "\n" + "\n".join(uncontrolled)
    assert ran > 3000 and refused > ran // 3
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert_caches_fresh(conn)
    # ValueError / TypeError are for callers that pass an unknown key or a non-mapping where a mapping is documented;
    # a bad VALUE must always be a ValidationError, so everything here must be about the shape of the argument
    allowed_shapes = ("key", "mapping", "changes", "iterable", "not supported", "unhashable", "is not", "argument")
    unexpected = [w for w in wrong_codes if not any(word in w.lower() for word in allowed_shapes)]
    assert unexpected == [], "\n" + "\n".join(unexpected)


def test_the_write_watch_sees_a_leaked_write_and_forgives_a_rolled_back_one(ctx):
    watch = WriteWatch(ctx.conn)
    assert watch.changed() is False
    ctx.conn.execute("BEGIN")
    ctx.conn.execute("UPDATE task SET title = 'אחר' WHERE id = ?", (ctx.tid,))
    ctx.conn.execute("ROLLBACK")
    assert watch.changed() is False  # the counter moved, the content did not
    tasks.update_task(ctx.session, ctx.tid, {"title": "כותרת חדשה"})
    assert watch.changed() is True
    assert watch.changed() is False  # a look is a new baseline
    ctx.conn.execute("UPDATE comment SET body = 'דלף' WHERE id = ?", (ctx.comment,))  # a write outside any service
    assert watch.changed() is True
