"""The list editors of the settings page (manager_ist/ui/settings_lists.py): what they ask the repository."""

from __future__ import annotations

import pytest

from manager_ist.ui.settings_lists import ListEditor, usage_text


def make_editor(ctx, qtbot, table: str, **kwargs) -> ListEditor:
    editor = ListEditor(ctx, table, "רשימה", "שם חדש", **kwargs)
    qtbot.addWidget(editor)
    return editor


def usage_column(editor: ListEditor) -> list[str]:
    return [editor.table.item(row, editor._state_column - 1).text() for row in range(editor.table.rowCount())]


@pytest.fixture
def asked(ctx, monkeypatch) -> list[tuple]:
    """Every usage question the editors put to the repository from now on: ("one", table, id) or ("all", table)."""
    repo, calls = ctx.repo, []
    about_one, about_all = repo.usage_count, repo.usage_counts

    def one(table: str, item_id: int) -> int:
        calls.append(("one", table, item_id))
        return about_one(table, item_id)

    def whole(table: str) -> dict[int, int]:
        calls.append(("all", table))
        return about_all(table)

    monkeypatch.setattr(repo, "usage_count", one)
    monkeypatch.setattr(repo, "usage_counts", whole)
    return calls


def test_the_usage_of_a_whole_list_is_one_question_not_one_per_row(ctx, qtbot, asked):
    repo = ctx.repo
    first, second, _unused = (repo.add_item("project", name) for name in ("אלפא", "בטא", "גמא"))
    for title, project in (("א", first), ("ב", first), ("ג", second)):
        repo.save_task({"title": title, "project_id": project}, [], [])
    editor = make_editor(ctx, qtbot, "project")
    asked.clear()
    editor.reload()
    assert usage_column(editor) == [usage_text(2), usage_text(1), usage_text(0)]
    assert asked == [("all", "project")]


def test_people_are_counted_once_per_task_whatever_their_roles(ctx, qtbot, asked):
    repo = ctx.repo
    dana, noam = repo.add_person("דנה"), repo.add_person("נועם")
    repo.save_task({"title": "א", "responsible_id": dana, "issuer_id": dana, "enterer_id": dana}, [noam], [])
    repo.save_task({"title": "ב", "issuer_id": noam}, [dana], [])
    editor = make_editor(ctx, qtbot, "person")
    asked.clear()
    editor.reload()
    assert usage_column(editor) == [usage_text(2), usage_text(2)]
    assert asked == [("all", "person")]


def test_an_empty_list_or_a_subtopic_list_without_a_subject_asks_nothing(ctx, qtbot, asked):
    editor = make_editor(ctx, qtbot, "project")
    editor.reload()
    subtopics = make_editor(ctx, qtbot, "subtopic", scope=lambda: None)
    subtopics.reload()
    assert asked == [] and usage_column(editor) == usage_column(subtopics) == []


def test_archiving_still_asks_how_many_tasks_use_that_one_item(ctx, qtbot, asked, dialogs):
    repo = ctx.repo
    project = repo.add_item("project", "בשימוש")
    repo.save_task({"title": "א", "project_id": project}, [], [])
    editor = make_editor(ctx, qtbot, "project")
    editor.table.setCurrentCell(0, 0)
    asked.clear()
    dialogs.expect("ask", False)  # "archive it?" - no
    editor.archive_button.click()
    assert asked == [("one", "project", project)]
    assert dialogs.texts("ask") and usage_text(1) in dialogs.texts("ask")[0]
