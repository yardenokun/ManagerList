"""Helpers shared by tests/test_worktypes.py and tests/test_field_values.py (plain module, imported by name).

Records are created through ``store.insert`` with the minimum columns, so these tests do not depend on the task,
project or people services that other work packages deliver.
"""

from __future__ import annotations

import itertools
import json
from contextlib import contextmanager

import pytest

from researchmanager.core import store
from researchmanager.core import worktypes as wt
from researchmanager.errors import ValidationError
from researchmanager.i18n import t

_counter = itertools.count(1)


def unique(prefix: str = "סוג בדיקה") -> str:
    """A unique Hebrew name, so tests never depend on what the seed (or another test) created."""
    return f"{prefix} {next(_counter)}"


@contextmanager
def refuses(code: str):
    """Expect a ValidationError with ``code``; also proves the Hebrew message formats with the supplied params."""
    with pytest.raises(ValidationError) as info:
        yield info
    assert info.value.code == code
    message = info.value.user_message()
    assert message != t("error.unexpected"), f"{code}: message could not be formatted"
    assert "{" not in message and "}" not in message


def _make(session, table: str, values: dict, archived: bool) -> int:
    if archived:
        values = {**values, "archived_at": store.now()}
    return store.insert(session, table, values, kind=table)


def make_person(session, name: str | None = None, *, archived: bool = False) -> int:
    name = name or unique("אדם")
    return _make(session, "person", {"display_name": name, "name_norm": store.norm(name)}, archived)


def make_category(session, name: str | None = None, *, archived: bool = False) -> int:
    name = name or unique("קטגוריה")
    return _make(session, "category", {"name": name, "name_norm": store.norm(name)}, archived)


def make_workflow(session, name: str | None = None, *, archived: bool = False) -> int:
    name = name or unique("תהליך")
    return _make(session, "workflow_definition", {"name": name, "name_norm": store.norm(name)}, archived)


def make_type(session, name: str | None = None, **kwargs) -> int:
    return wt.create_work_type(session, name or unique(), **kwargs)


def make_task(session, work_type_id: int | None = None, title: str | None = None, *, archived: bool = False) -> int:
    title = title or unique("משימה")
    values: dict = {"title": title, "title_norm": store.norm(title), "work_type_id": work_type_id}
    if archived:
        values["archived_at"] = store.now()
    return store.insert(session, "task", values, kind="task")


def make_project(
    session, work_type_id: int | None = None, name: str | None = None, *, parent_id: int | None = None,
    archived: bool = False,
) -> int:
    name = name or unique("פרויקט")
    values: dict = {"name": name, "name_norm": store.norm(name), "work_type_id": work_type_id, "parent_id": parent_id}
    if archived:
        values["archived_at"] = store.now()
    return store.insert(session, "project", values, kind="project")


def make_entity(session, kind: str, work_type_id: int | None = None, **kwargs) -> int:
    """A task or project (``kind``) with the given work type."""
    return (make_task if kind == "task" else make_project)(session, work_type_id, **kwargs)


def make_field(session, type_id: int, data_type: str, label: str | None = None, **kwargs) -> int:
    return wt.create_field(session, type_id, label or unique("שדה"), data_type, **kwargs)


def make_choice_field(
    session, type_id: int, labels=("אלף", "בית", "גימל"), *, multi: bool = False, label: str | None = None, **kwargs
) -> tuple[int, list[int]]:
    """A (multi)choice field with the given option labels; returns ``(field_id, [choice ids in order])``."""
    field_id = make_field(session, type_id, "multichoice" if multi else "choice", label, **kwargs)
    return field_id, [wt.add_choice(session, field_id, text) for text in labels]


def audit_rows(conn, entity_kind: str | None = None, entity_id: int | None = None, operation: str | None = None):
    sql = "SELECT * FROM audit_log WHERE (? IS NULL OR entity_kind = ?) AND (? IS NULL OR entity_id = ?) "
    sql += "AND (? IS NULL OR operation = ?) ORDER BY id"
    return conn.execute(sql, (entity_kind, entity_kind, entity_id, entity_id, operation, operation)).fetchall()


def audit_ops(conn, entity_kind: str | None = None, entity_id: int | None = None) -> list[str]:
    return [row["operation"] for row in audit_rows(conn, entity_kind, entity_id)]


def audit_count(conn) -> int:
    return conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0]


def changes_of(row) -> dict:
    return json.loads(row["changes_json"]) if row["changes_json"] else {}


def count_rows(conn, table: str) -> int:
    assert table in {
        "task_field_value", "project_field_value", "task_field_choice", "project_field_choice",
        "field_definition", "field_choice", "work_type",
    }  # fmt: skip
    return conn.execute("SELECT COUNT(*) FROM " + table).fetchone()[0]  # noqa: S608
