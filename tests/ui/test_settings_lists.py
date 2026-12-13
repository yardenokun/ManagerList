"""The list editors of the settings page (manager_ist/ui/settings_lists.py): what they ask the repository."""

from __future__ import annotations

from datetime import date

import pytest
from PySide6.QtWidgets import QMenu

from manager_ist.repo import UserError
from manager_ist.ui.settings_lists import CHOOSE_STATUS, ListEditor, usage_text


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
    first, second, _unused = (repo.add_item("subject", name) for name in ("אלפא", "בטא", "גמא"))
    for title, subject in (("א", first), ("ב", first), ("ג", second)):
        repo.save_task({"title": title, "subject_id": subject}, [], [])
    editor = make_editor(ctx, qtbot, "subject")
    asked.clear()
    editor.reload()
    assert usage_column(editor) == [usage_text(2), usage_text(1), usage_text(0)]
    assert asked == [("all", "subject")]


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
    editor = make_editor(ctx, qtbot, "subject")
    editor.reload()
    subtopics = make_editor(ctx, qtbot, "subtopic", scope=lambda: None)
    subtopics.reload()
    assert asked == [] and usage_column(editor) == usage_column(subtopics) == []


def test_archiving_still_asks_how_many_tasks_use_that_one_item(ctx, qtbot, asked, dialogs):
    repo = ctx.repo
    subject = repo.add_item("subject", "בשימוש")
    repo.save_task({"title": "א", "subject_id": subject}, [], [])
    editor = make_editor(ctx, qtbot, "subject")
    editor.table.setCurrentCell(0, 0)
    asked.clear()
    dialogs.expect("ask", False)  # "archive it?" - no
    editor.archive_button.click()
    assert asked == [("one", "subject", subject)]
    assert dialogs.texts("ask") and usage_text(1) in dialogs.texts("ask")[0]


# ------------------------------------------------------------------------------------------------ deleting


def live(ctx, editor: ListEditor) -> ListEditor:
    """Redraws the editor when the data changes, as the settings page does."""
    ctx.data_changed.connect(editor.reload)
    return editor


def select(editor: ListEditor, name: str) -> None:
    editor.table.setCurrentCell([editor.table.item(r, 0).text() for r in range(editor.table.rowCount())].index(name), 0)


def names(editor: ListEditor) -> list[str]:
    return [editor.table.item(row, 0).text() for row in range(editor.table.rowCount())]


def save(repo, title="משימה", **fields) -> int:
    return repo.save_task({"title": title, **fields}, fields.pop("participants", []), [])


def test_the_delete_button_follows_the_selection_and_has_a_name_a_tooltip_and_a_tab_stop(ctx, qtbot):
    ctx.repo.add_item("subject", "נושא")
    editor = make_editor(ctx, qtbot, "subject")
    assert editor.delete_button.accessibleName() == editor.delete_button.toolTip() == "מחיקה..."
    editor.table.clearSelection()
    editor.table.setCurrentCell(-1, -1)
    assert not editor.delete_button.isEnabled()
    select(editor, "נושא")
    assert editor.delete_button.isEnabled()
    order, widget = [], editor.name_edit
    while True:  # the tab order: the button comes between the archive button and the "show archived" box
        widget = widget.nextInFocusChain()
        order.append(widget)
        if widget is editor.name_edit or len(order) > 60:
            break
    assert order.index(editor.archive_button) < order.index(editor.delete_button) < order.index(editor.show_archived)


def test_an_unused_item_is_deleted_after_the_question_and_cancelling_deletes_nothing(ctx, qtbot, dialogs):
    repo = ctx.repo
    repo.add_item("subject", "ישן")
    editor = live(ctx, make_editor(ctx, qtbot, "subject"))
    select(editor, "ישן")
    dialogs.expect("ask", False)
    editor.delete_button.click()
    question = dialogs.texts("ask")[0]
    assert question.splitlines()[0] == 'למחוק לצמיתות את "ישן"?'
    assert question.splitlines()[1].startswith("אי אפשר לבטל את המחיקה. אפשר להעביר לארכיון במקום")
    assert len(question.splitlines()) == 2  # unused: no line about tasks
    kwargs = dialogs.calls[0][2]
    assert (kwargs["yes"], kwargs["no"]) == ("מחיקה לצמיתות", "ביטול") and not kwargs.get("default_yes")
    assert names(editor) == ["ישן"] and [s["name"] for s in repo.list_items("subject")] == ["ישן"]  # "ביטול" is the default
    dialogs.expect("ask", True)
    editor.delete_button.click()
    qtbot.wait(10)
    assert names(editor) == [] and repo.list_items("subject", include_archived=True) == []


def test_deleting_the_person_who_is_me_forgets_him_so_the_next_person_added_is_not_me(ctx, qtbot, dialogs):
    from manager_ist import today

    repo = ctx.repo
    repo.add_person("ראשון")
    last = repo.add_person("אחרון")
    ctx.set_pref(today.PREF_ME, last)
    editor = live(ctx, make_editor(ctx, qtbot, "person"))
    select(editor, "ראשון")
    dialogs.expect("ask", True)
    editor.delete_button.click()  # somebody else: "me" stays
    qtbot.wait(10)
    assert today.me_id(ctx.workspace.prefs) == last
    select(editor, "אחרון")
    dialogs.expect("ask", True)
    editor.delete_button.click()
    qtbot.wait(10)
    assert today.me_id(ctx.workspace.prefs) is None  # SQLite hands his number to the next person: not "me"


def test_a_used_item_says_how_many_tasks_lose_it_and_they_keep_the_rest(ctx, qtbot, dialogs):
    repo = ctx.repo
    subject = repo.add_item("subject", "נושא")
    first, second = save(repo, "א", subject_id=subject), save(repo, "ב", subject_id=subject)
    repo.set_task_archived(second, True)
    editor = live(ctx, make_editor(ctx, qtbot, "subject"))
    select(editor, "נושא")
    dialogs.expect("ask", True)
    editor.delete_button.click()
    qtbot.wait(10)
    assert "יש 2 משימות" in dialogs.texts("ask")[0] and "השדה יישאר ריק" in dialogs.texts("ask")[0]
    assert "הפריט יישאר במשימות הקיימות" in dialogs.texts("ask")[0]
    assert names(editor) == [] and repo.get_task(first)["subject_id"] is None
    assert [r.title for r in repo.all_tasks(date.today())] == ["א", "ב"]


def test_a_subject_question_counts_its_subtopics_and_they_go_with_it(ctx, qtbot, dialogs):
    repo = ctx.repo
    subject = repo.add_item("subject", "נושא")
    sub = repo.add_subtopic(subject, "תת א")
    repo.add_subtopic(subject, "תת ב")
    task = save(repo, "א", subtopic_id=sub)
    editor = live(ctx, make_editor(ctx, qtbot, "subject"))
    select(editor, "נושא")
    dialogs.expect("ask", True)
    editor.delete_button.click()
    assert "יימחקו גם 2 תתי־נושאים" in dialogs.texts("ask")[0] and "יש משימה אחת" in dialogs.texts("ask")[0]
    assert repo.list_subtopics(include_archived=True) == []
    assert (repo.get_task(task)["subject_id"], repo.get_task(task)["subtopic_id"]) == (None, None)


def test_a_subtopic_is_deleted_from_its_own_list(ctx, qtbot, dialogs):
    repo = ctx.repo
    subject = repo.add_item("subject", "נושא")
    sub = repo.add_subtopic(subject, "תת")
    task = save(repo, "א", subtopic_id=sub)
    editor = live(ctx, make_editor(ctx, qtbot, "subtopic", scope=lambda: subject))
    select(editor, "תת")
    dialogs.expect("ask", True)
    editor.delete_button.click()
    qtbot.wait(10)
    assert repo.list_subtopics(include_archived=True) == [] and names(editor) == []
    assert (repo.get_task(task)["subject_id"], repo.get_task(task)["subtopic_id"]) == (subject, None)


def test_a_task_type_question_says_that_the_default_steps_go_and_the_files_do_not(ctx, qtbot, dialogs):
    repo = ctx.repo
    type_id = repo.add_item("task_type", "סוג")
    repo.set_type_steps(type_id, ["א", "ב", "ג"])
    task = save(repo, "משימה", type_id=type_id)
    editor = make_editor(ctx, qtbot, "task_type")
    select(editor, "סוג")
    dialogs.expect("ask", True)
    editor.delete_button.click()
    question = dialogs.texts("ask")[0]
    assert "יימחקו גם 3 שלבי ברירת המחדל" in question and "קבצי הפורמטים שהועתקו אינם נמחקים" in question
    assert repo.get_task(task)["type_id"] is None and type_id not in [t["id"] for t in repo.list_items("task_type")]
    assert repo.type_steps(type_id) == []


def test_a_person_question_says_that_they_leave_the_participants_too(ctx, qtbot, dialogs):
    repo = ctx.repo
    dana, noam, ruth = repo.add_person("דנה"), repo.add_person("נועם"), repo.add_person("רות")
    task = save(repo, "משימה", responsible_id=ruth, participants=[dana, noam])
    editor = live(ctx, make_editor(ctx, qtbot, "person"))
    select(editor, "דנה")
    dialogs.expect("ask", True)
    editor.delete_button.click()
    qtbot.wait(10)
    assert "יש משימה אחת" in dialogs.texts("ask")[0] and "האדם יוסר גם מהמשתתפים הנוספים" in dialogs.texts("ask")[0]
    assert repo.get_task(task)["participants"] == [noam] and "דנה" not in names(editor)


def test_a_used_status_asks_where_its_tasks_go_and_cancelling_changes_nothing(ctx, qtbot, dialogs):
    repo = ctx.repo
    waiting = next(s["id"] for s in repo.list_items("status") if s["kind"] == "waiting")
    task = save(repo, "משימה", status_id=waiting)
    editor = live(ctx, make_editor(ctx, qtbot, "status"))
    select(editor, "ממתין לאישור")
    dialogs.expect("pick_one", None)  # cancelled in the chooser
    editor.delete_button.click()
    name, args, kwargs = dialogs.calls[0]
    assert name == "pick_one" and args[0] == "מחיקת סטטוס"
    assert 'יש משימה אחת שמשתמשת בסטטוס "ממתין לאישור"' in args[1] and "לאיזה סטטוס להעביר" in args[1]
    assert "ממתין לאישור" not in args[2] and kwargs["ok"] == "מחיקה והעברה"  # the choices are the other active ones
    others = [s for s in repo.list_items("status") if s["id"] != waiting and not s["recurring"]]  # never a recurring one
    assert args[2] == [CHOOSE_STATUS] + [s["name"] for s in others]
    assert "אפשר להעביר לארכיון במקום" in args[1]
    assert repo.get_task(task)["status_id"] == waiting and "ממתין לאישור" in names(editor)
    assert [n for n, *_ in dialogs.calls] == ["pick_one"]  # no second question after a cancel
    working = [s["name"] for s in others].index("בתהליך") + 1  # (+ the first entry)
    dialogs.expect("pick_one", 0)  # Enter on the first entry (nothing chosen) deletes nothing
    editor.delete_button.click()
    qtbot.wait(10)
    assert repo.get_task(task)["status_id"] == waiting and "ממתין לאישור" in names(editor)
    dialogs.expect("pick_one", working)
    editor.delete_button.click()
    qtbot.wait(10)
    assert repo.get_task(task)["status_id"] == next(s["id"] for s in repo.list_items("status") if s["name"] == "בתהליך")
    assert "ממתין לאישור" not in names(editor)


def test_an_unused_status_is_deleted_with_the_plain_question(ctx, qtbot, dialogs):
    repo = ctx.repo
    repo.add_item("status", "זמני", kind="in_progress")
    editor = live(ctx, make_editor(ctx, qtbot, "status"))
    select(editor, "זמני")
    dialogs.expect("ask", True)
    editor.delete_button.click()
    qtbot.wait(10)
    assert "זמני" not in names(editor) and [n for n, *_ in dialogs.calls] == ["ask"]


@pytest.mark.parametrize("kind", ["done", "not_started"])
def test_the_last_active_done_or_not_started_status_is_refused_before_any_question(ctx, qtbot, dialogs, kind):
    repo = ctx.repo
    status = next(s for s in repo.list_items("status") if s["kind"] == kind)
    editor = make_editor(ctx, qtbot, "status")
    select(editor, status["name"])
    editor.delete_button.click()
    assert dialogs.calls == []  # the refusal is on the screen, not in a box
    assert "חייב להישאר לפחות סטטוס פעיל אחד מסוג" in editor.error.text() and not editor.error.isHidden()
    assert status["name"] in names(editor)


def test_the_context_menu_has_archive_and_delete_and_delete_works_from_it(ctx, qtbot, dialogs, monkeypatch):
    repo = ctx.repo
    repo.add_item("subject", "נושא")
    editor = live(ctx, make_editor(ctx, qtbot, "subject"))
    editor.show()
    shown = []
    monkeypatch.setattr(QMenu, "popup", lambda self, pos, action=None: shown.append(self))
    editor._show_menu(editor.table.visualItemRect(editor.table.item(0, 0)).center())
    menu = shown[0]
    assert [a.text() for a in menu.actions()] == ["העברה לארכיון", "מחיקה..."]
    assert all(not a.icon().isNull() for a in menu.actions())
    dialogs.expect("ask", True)
    menu.actions()[1].trigger()
    qtbot.wait(10)
    assert names(editor) == [] and repo.list_items("subject", include_archived=True) == []
    editor._show_menu(editor.table.rect().center())  # on no row: no menu
    assert len(shown) == 1


def test_a_failed_deletion_is_shown_on_the_screen_and_the_list_is_redrawn(ctx, qtbot, dialogs, monkeypatch):
    repo = ctx.repo
    repo.add_item("subject", "נושא")
    editor = make_editor(ctx, qtbot, "subject")
    select(editor, "נושא")

    def refuse(*_args):
        raise UserError("לא ניתן לשמור את השינויים")

    monkeypatch.setattr(repo, "delete_item", refuse)
    dialogs.expect("ask", True)
    editor.delete_button.click()
    assert editor.error.text() == "לא ניתן לשמור את השינויים" and names(editor) == ["נושא"]
