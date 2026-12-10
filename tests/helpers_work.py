"""Builders and assertions shared by the work-service tests (tasks, projects, steps, progress caches, history).

A plain module imported by name (``from helpers_work import ...``). Everything is created through the public
services, so the tests exercise the same paths the application uses; names are unique so no test depends on what
the seed (or another test) created.
"""

from __future__ import annotations

import hashlib
import itertools
import json
from collections.abc import Iterable
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from researchmanager.core import classification as cls
from researchmanager.core import people, projects, steps, tasks, work_progress, worktypes
from researchmanager.errors import ValidationError
from researchmanager.i18n import t

_counter = itertools.count(1)
TODAY = "2026-06-15"  # the calendar day every deadline assertion of the work tests is judged against


def unique(prefix: str = "פריט") -> str:
    return f"{prefix} {next(_counter)}"


@contextmanager
def refuses(code: str):
    """Expect a ValidationError with ``code``; also proves its Hebrew message formats with the supplied params."""
    with pytest.raises(ValidationError) as info:
        yield info
    assert info.value.code == code, f"expected {code!r}, got {info.value.code!r} ({info.value.detail})"
    message = info.value.user_message()
    assert message != t("error.unexpected"), f"{code}: the message could not be formatted"
    assert "{" not in message and "}" not in message


# ------------------------------------------------------------------------------------------------ people, labels


def person(session, name: str | None = None, *, archived: bool = False) -> int:
    pid = people.create_person(session, name or unique("אדם"))
    if archived:
        people.archive_person(session, pid)
    return pid


def tag(session, name: str | None = None, *, archived: bool = False) -> int:
    tid = cls.create_tag(session, name or unique("תגית"))
    if archived:
        cls.archive_tag(session, tid)
    return tid


def category(session, name: str | None = None, *, archived: bool = False) -> int:
    cid = cls.create_category(session, name or unique("קטגוריה"))
    if archived:
        cls.archive_category(session, cid)
    return cid


def priority(session, name: str | None = None) -> int:
    return cls.create_priority(session, name or unique("עדיפות"))


def subject(session, name: str | None = None, *, parent_id: int | None = None) -> int:
    return cls.create_subject(session, name or unique("נושא"), parent_id=parent_id)


def status_label(session, state: str, name: str | None = None) -> int:
    return cls.create_status_label(session, name or unique("תווית"), state)


def work_type(session, name: str | None = None, **kwargs) -> int:
    """A work type that applies to tasks, projects and sub-projects unless told otherwise."""
    kwargs.setdefault("applies_task", True)
    kwargs.setdefault("applies_project", True)
    kwargs.setdefault("applies_subproject", True)
    return worktypes.create_work_type(session, name or unique("סוג"), **kwargs)


# ------------------------------------------------------------------------------------------------ work items


def project(session, name: str | None = None, **kwargs) -> int:
    return projects.create_project(session, name or unique("פרויקט"), **kwargs)


def task(session, title: str | None = None, **kwargs) -> int:
    return tasks.create_task(session, title or unique("משימה"), **kwargs)


def add_steps(session, task_id: int, total: int, done: int = 0) -> list[int]:
    """*total* steps on the task, the first *done* of them completed."""
    ids = [steps.add_step(session, task_id, unique("צעד")) for _ in range(total)]
    for step_id in ids[:done]:
        steps.set_step_state(session, step_id, "done")
    return ids


def step_task(session, total: int, done: int = 0, *, project_id: int | None = None, **kwargs) -> int:
    """A task with *total* steps of which *done* are done (equal-steps progress)."""
    task_id = task(session, project_id=project_id, **kwargs)
    add_steps(session, task_id, total, done)
    return task_id


def tree(session, depth: int = 3) -> list[int]:
    """A chain of nested projects, root first (``depth`` levels)."""
    ids: list[int] = []
    for _ in range(depth):
        ids.append(project(session, parent_id=ids[-1] if ids else None))
    return ids


# ------------------------------------------------------------------------------------------------ inspection


def audit_rows(conn, kind: str, entity_id: int, operation: str | None = None) -> list:
    sql = "SELECT * FROM audit_log WHERE entity_kind = ? AND entity_id = ?"
    params: list[object] = [kind, entity_id]
    if operation is not None:
        sql += " AND operation = ?"
        params.append(operation)
    return conn.execute(sql + " ORDER BY id", params).fetchall()


def audit_ops(conn, kind: str, entity_id: int) -> list[str]:
    return [r["operation"] for r in audit_rows(conn, kind, entity_id)]


def audit_changes(row) -> dict:
    return json.loads(row["changes_json"]) if row["changes_json"] else {}


def progress_rows(conn, kind: str, entity_id: int) -> list:
    return conn.execute(
        "SELECT * FROM progress_history WHERE entity_kind = ? AND entity_id = ? ORDER BY id", (kind, entity_id)
    ).fetchall()


def deadline_rows(conn, kind: str, entity_id: int, field: str | None = None) -> list:
    sql = "SELECT * FROM deadline_history WHERE entity_kind = ? AND entity_id = ?"
    params: list[object] = [kind, entity_id]
    if field is not None:
        sql += " AND field = ?"
        params.append(field)
    return conn.execute(sql + " ORDER BY id", params).fetchall()


def count(conn, table: str, where: str = "1=1", params: tuple = ()) -> int:
    return int(conn.execute("SELECT COUNT(*) FROM " + table + " WHERE " + where, params).fetchone()[0])  # noqa: S608


def db_fingerprint(conn, tables: Iterable[str] | None = None) -> str:
    """A hash of every row of every table (sequences included): equal before and after means nothing was written.
    ``tables`` limits it to those tables (plus the sequences) when a test makes thousands of calls."""
    digest = hashlib.sha256()
    names = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name")]
    if tables is not None:
        wanted = {*tables, "sqlite_sequence"}
        names = [n for n in names if n in wanted]
    for name in names:
        digest.update(name.encode("utf-8"))
        for row in conn.execute("SELECT * FROM " + name):  # noqa: S608
            digest.update(repr(tuple(row)).encode("utf-8"))
    return digest.hexdigest()


def file_sha256(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def assert_caches_fresh(conn) -> None:
    """THE invariant of the progress caches: every stored figure equals a fresh computation."""
    mismatches = work_progress.check_caches(conn)
    assert mismatches == [], mismatches


def task_pct(conn, task_id: int) -> float | None:
    return conn.execute("SELECT progress_pct FROM task WHERE id = ?", (task_id,)).fetchone()[0]


def project_pct(conn, project_id: int) -> float | None:
    return conn.execute("SELECT progress_pct FROM project WHERE id = ?", (project_id,)).fetchone()[0]


class Boom(RuntimeError):
    """The failure the rollback tests inject."""


def explode_in(monkeypatch, module, name: str) -> None:
    """Make ``module.name`` raise ``Boom`` (a failure in the MIDDLE of a compound operation: the services call their
    progress refresh after they have written, so the test proves that everything written is rolled back)."""

    def fail(*args, **kwargs):
        raise Boom(name)

    monkeypatch.setattr(module, name, fail)


class Clock:
    """A controllable clock for the services' stamps (``store.now`` and the audit timestamp).

    The real clock of Windows ticks about every 15 ms, so two quick operations of a test can share one stamp: tests
    that compare ``updated_at`` or the ORDER of history rows use this instead. Every call moves time on by ``step``
    seconds; ``set`` jumps to a given UTC time (``"YYYY-MM-DDTHH:MM:SS"``)."""

    def __init__(self, start: str = "2026-06-01T08:00:00", step: float = 1.0) -> None:
        self.current = datetime.fromisoformat(start)
        self.step = timedelta(seconds=step)

    def set(self, moment: str) -> None:
        self.current = datetime.fromisoformat(moment)

    def __call__(self) -> str:
        self.current += self.step
        return self.current.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def fake_clock(monkeypatch, start: str = "2026-06-01T08:00:00", step: float = 1.0) -> Clock:
    from researchmanager.core import audit, store

    clock = Clock(start, step)
    monkeypatch.setattr(store, "now", clock)
    monkeypatch.setattr(audit, "utc_now", clock)
    return clock
