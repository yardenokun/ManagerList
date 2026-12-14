"""The default steps of a task type in the task dialog: the automatic steps of a new task and the ids that travel with
them, "התאמת שלבים" for the suggested ones (the picker and the editor around it), the question about the folder with
the formats, the menu of such a step (open its folder, open a format, make its folder). Real repository, files and
folders in tmp_path; the picker, the preview and the message boxes are patched (see conftest)."""

from __future__ import annotations

import os
from datetime import date
from types import SimpleNamespace

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QMenu

from manager_ist import step_formats
from manager_ist.ui import folders_dialog, stage_picker, type_folders, widgets
from manager_ist.ui.folders_dialog import Review
from manager_ist.ui.stage_picker import TypeStepPicker
from manager_ist.ui.task_dialog import TaskDialog

TYPE = "מחקר"
QUESTION = "ליצור תיקייה לשלב זה עם הפורמטים והדוגמאות המוכנים?"
MAKE_FOLDER = "יצירת תיקייה עם הפורמטים..."
real_choose_type_steps = stage_picker.choose_type_steps


class Preview:
    """Stands in for the preview dialog: `preview.answer("create")` makes every folder it can, "skip" saves without
    folders, "back" returns to the form. `preview.seen` lists (project, items, looks); an unanswered preview fails."""

    def __init__(self, monkeypatch):
        self.seen: list[tuple] = []
        self._answers: list[str] = []
        monkeypatch.setattr(folders_dialog, "review", self._review)

    def answer(self, *modes: str) -> None:
        self._answers.extend(modes)

    def _review(self, parent, project, items, looks, notice="") -> Review:
        self.seen.append((project, items, looks))
        if not self._answers:
            pytest.fail(f"unexpected preview of {project}")
        mode = self._answers.pop(0)
        usable = {item.index for item, look in zip(items, looks, strict=True) if look.state in ("new", "exists")}
        return Review(mode, frozenset(usable) if mode == "create" else frozenset())


class TypePicker:
    """Stands in for the picker of the default steps: `picker.answer([row ids])` is what its next opening returns
    (None = cancelled); `picker.opened` lists (ids offered, ids present)."""

    def __init__(self, monkeypatch):
        self.opened: list[tuple[list[int], set[int]]] = []
        self._answers: list[list[int] | None] = []
        monkeypatch.setattr(stage_picker, "choose_type_steps", self._choose)

    def answer(self, *answers: list[int] | None) -> None:
        self._answers.extend(answers)

    def _choose(self, parent, offered: list[dict], present: set[int]):
        self.opened.append(([row["id"] for row in offered], set(present)))
        if not self._answers:
            pytest.fail("unexpected picker of default steps")
        ids = self._answers.pop(0)
        return None if ids is None else [row for row in offered if row["id"] in ids]


@pytest.fixture
def preview(monkeypatch) -> Preview:
    return Preview(monkeypatch)


@pytest.fixture
def type_picker(monkeypatch) -> TypePicker:
    return TypePicker(monkeypatch)


@pytest.fixture
def base(tmp_path):
    """Where the task folders of a test are made (tmp_path itself holds the workspace)."""
    folder = tmp_path / "תיקיית עבודה"
    folder.mkdir()
    return folder


@pytest.fixture
def research(ctx, tmp_path) -> SimpleNamespace:
    """A task type with two automatic steps and two suggested ones. The second step has a folder name and two formats
    (a file and a folder with a file in it), the fourth has one format and no folder name."""
    repo, workspace = ctx.repo, str(ctx.workspace.folder)
    type_id = repo.add_item("task_type", TYPE)
    ids = repo.set_type_step_rows(type_id, [
        {"title": "הגדרת השאלה", "mode": "auto"},
        {"title": "איסוף חומר", "mode": "auto", "folder_name": "חומרים"},
        {"title": "סקירת ספרות", "mode": "suggested", "folder_name": "ספרות"},
        {"title": "כתיבת דוח", "mode": "suggested"},
    ])  # fmt: skip
    source = tmp_path / "מקור"
    (source / "דוגמאות").mkdir(parents=True)
    (source / "טופס איסוף.docx").write_bytes(b"form")
    (source / "דוגמאות" / "דוגמה.xlsx").write_bytes(b"sample")
    (source / "תבנית דוח.docx").write_bytes(b"report")
    for step_id, title, name in ((ids[1], "איסוף חומר", "טופס איסוף.docx"), (ids[1], "איסוף חומר", "דוגמאות"),
                                 (ids[3], "כתיבת דוח", "תבנית דוח.docx")):  # fmt: skip
        repo.add_step_format(step_id, step_formats.attach(workspace, TYPE, title, str(source / name)))
    return SimpleNamespace(type_id=type_id, ids=ids)


def new_dialog(ctx, qtbot, type_name: str = TYPE, task_id: int | None = None) -> TaskDialog:
    ctx.set_today(date(2026, 12, 10))
    dlg = TaskDialog(ctx, task_id)
    qtbot.addWidget(dlg)
    if task_id is None:
        dlg.title.setText("מחקר חדש")
        dlg.combos["type_id"].setCurrentIndex(dlg.combos["type_id"].findText(type_name))
    return dlg


def titles(dlg) -> list[str]:
    return [step["title"] for step in dlg.steps.steps()]


def step_ids(dlg) -> list[int | None]:
    return [step.get("type_step_id") for step in dlg.steps.steps()]


def texts(menu: QMenu) -> list[str]:
    return [action.text() for action in menu.actions() if not action.isSeparator()]


def trigger(menu: QMenu, text: str) -> None:
    next(action for action in menu.actions() if action.text() == text).trigger()


def listing(path) -> list[str]:
    return sorted(os.listdir(path))


def picker_rows(picker: TypeStepPicker) -> list[tuple[str, bool | None]]:
    """(text, ticked) of every row of the picker; a group title has None."""
    items = [picker.list.item(row) for row in range(picker.list.count())]
    return [
        (item.text(), item.checkState() == Qt.CheckState.Checked if item.flags() & Qt.ItemFlag.ItemIsUserCheckable else None)
        for item in items
    ]


def type_a_step(dlg, title: str) -> None:
    dlg.steps.add()
    dlg.steps.list.indexWidget(dlg.steps.list.currentIndex()).setText(title)
    dlg.steps.commit_edit()


# ------------------------------------------------------------------------------------------------ a new task


def test_a_new_task_gets_the_automatic_steps_of_its_type_and_remembers_where_they_came_from(ctx, qtbot, research):
    dlg = new_dialog(ctx, qtbot)
    assert titles(dlg) == ["הגדרת השאלה", "איסוף חומר"]  # the suggested ones are only offered
    assert step_ids(dlg) == research.ids[:2]
    dlg.save_button.click()
    task = ctx.repo.get_task(dlg.saved_ids[0])
    assert [(s["title"], s["type_step_id"]) for s in task["steps"]] == [
        ("הגדרת השאלה", research.ids[0]), ("איסוף חומר", research.ids[1]),
    ]  # fmt: skip
    again = new_dialog(ctx, qtbot, task_id=dlg.saved_ids[0])  # editing keeps the link
    assert step_ids(again) == research.ids[:2]
    again.save_button.click()
    assert [s["type_step_id"] for s in ctx.repo.get_task(dlg.saved_ids[0])["steps"]] == research.ids[:2]


def test_steps_typed_by_hand_have_no_default_step(ctx, qtbot, research):
    dlg = new_dialog(ctx, qtbot)
    type_a_step(dlg, "שלב שלי")
    assert step_ids(dlg) == [*research.ids[:2], None]


def test_a_step_that_was_deleted_from_the_type_loses_only_the_link(ctx, qtbot, research):
    dlg = new_dialog(ctx, qtbot)
    dlg.save_button.click()
    ctx.repo.set_type_step_rows(research.type_id, [{"id": research.ids[0], "title": "הגדרת השאלה"}])
    task = ctx.repo.get_task(dlg.saved_ids[0])
    assert [(s["title"], s["type_step_id"]) for s in task["steps"]] == [("הגדרת השאלה", research.ids[0]), ("איסוף חומר", None)]


def test_the_picker_button_is_enabled_only_for_a_type_with_suggested_steps(ctx, qtbot, research):
    dlg = new_dialog(ctx, qtbot)
    button = dlg.steps.pick_button
    assert button.isEnabled() and not button.isHidden() and button.text() == "התאמת שלבים"
    assert "שלבי ברירת המחדל" in button.toolTip()
    ctx.repo.set_type_step_rows(research.type_id, [{"id": i, "title": t, "mode": "auto"} for i, t in zip(
        research.ids, ("א", "ב", "ג", "ד"), strict=True)])  # nothing is suggested any more
    other = new_dialog(ctx, qtbot)
    other.combos["type_id"].setCurrentIndex(other.combos["type_id"].findText(TYPE))
    assert not other.steps.pick_button.isEnabled() and "מוצעים" in other.steps.pick_button.toolTip()
    other.combos["type_id"].setCurrentIndex(other.combos["type_id"].findText("משימה כללית"))
    assert not other.steps.pick_button.isEnabled()


# ------------------------------------------------------------------------------------------------ the picker


def test_the_picker_starts_with_the_automatic_steps_ticked_and_the_suggested_ones_not(ctx, qtbot, research):
    offered = ctx.repo.type_step_rows(research.type_id)
    picker = TypeStepPicker(offered, set())
    qtbot.addWidget(picker)
    assert picker.windowTitle() == "התאמת שלבים"
    assert picker_rows(picker) == [
        ("שלבים אוטומטיים", None), ("הגדרת השאלה", True), ("איסוף חומר", True),
        ("שלבים מוצעים", None), ("סקירת ספרות", False), ("כתיבת דוח", False),
    ]  # fmt: skip
    assert [row["id"] for row in picker.chosen()] == research.ids[:2] and picker.count_label.text() == "במשימה: 2 שלבים"
    assert "תיקייה: " in picker.list.item(4).toolTip() and "פורמטים: 1" in picker.list.item(5).toolTip()


def test_the_picker_ticks_what_the_task_has_and_returns_the_ticked_in_the_order_of_the_type(ctx, qtbot, research):
    offered = ctx.repo.type_step_rows(research.type_id)
    picker = TypeStepPicker(offered, {research.ids[3]})  # the task has one step of the type: no automatic one is ticked
    qtbot.addWidget(picker)
    assert [row["id"] for row in picker.chosen()] == [research.ids[3]] and picker.count_label.text() == "שלב אחד במשימה"
    for row in range(picker.list.count()):
        item = picker.list.item(row)
        if item.text() in ("סקירת ספרות", "איסוף חומר"):
            item.setCheckState(Qt.CheckState.Checked)
    assert [row["id"] for row in picker.chosen()] == [research.ids[1], research.ids[2], research.ids[3]]  # type order
    for row in range(picker.list.count()):
        picker.list.item(row).setCheckState(Qt.CheckState.Unchecked)
    assert picker.chosen() == [] and picker.count_label.text() == "אין שלבים במשימה"


def test_the_picker_shows_only_the_groups_that_have_steps(ctx, qtbot, research):
    suggested = [row for row in ctx.repo.type_step_rows(research.type_id) if row["mode"] == "suggested"]
    picker = TypeStepPicker(suggested, set())
    qtbot.addWidget(picker)
    assert picker_rows(picker) == [("שלבים מוצעים", None), ("סקירת ספרות", False), ("כתיבת דוח", False)]
    assert picker.chosen() == []


def test_the_real_picker_returns_the_ticked_steps_and_none_when_cancelled(ctx, qtbot, research, modal):
    offered = ctx.repo.type_step_rows(research.type_id)

    def tick_the_last(dialog):
        dialog.list.item(dialog.list.count() - 1).setCheckState(Qt.CheckState.Checked)
        dialog.accept()

    modal(tick_the_last)
    chosen = real_choose_type_steps(None, offered, set())
    assert [row["id"] for row in chosen] == [research.ids[0], research.ids[1], research.ids[3]]
    modal(lambda dialog: dialog.reject())
    assert real_choose_type_steps(None, offered, set()) is None


def test_the_button_adds_the_suggested_steps_next_to_the_steps_of_their_type(ctx, qtbot, research, type_picker):
    dlg = new_dialog(ctx, qtbot)
    type_a_step(dlg, "שלב שלי")
    type_picker.answer(research.ids)  # everything ticked
    dlg.steps.pick_button.click()
    assert type_picker.opened == [(research.ids, set(research.ids[:2]))]
    assert titles(dlg) == ["הגדרת השאלה", "איסוף חומר", "סקירת ספרות", "כתיבת דוח", "שלב שלי"]  # his step keeps its place
    assert step_ids(dlg) == [*research.ids, None] and dlg.steps.touched
    dlg.save_button.click()
    assert [s["type_step_id"] for s in ctx.repo.get_task(dlg.saved_ids[0])["steps"]] == [*research.ids, None]


def test_a_step_that_comes_back_goes_before_the_steps_that_come_after_it(ctx, qtbot, research, type_picker, dialogs):
    a0, a1, s0, s1 = research.ids
    dlg = new_dialog(ctx, qtbot)
    type_picker.answer([a1, s1], [a0, a1, s1])
    dialogs.expect("ask", True)
    dlg.steps.pick_button.click()  # the first step leaves, the last suggested one comes
    assert step_ids(dlg) == [a1, s1]
    dlg.steps.pick_button.click()
    assert step_ids(dlg) == [a0, a1, s1] and type_picker.opened[1][1] == {a1, s1}


def test_unticking_a_step_takes_it_out_after_a_question(ctx, qtbot, research, type_picker, dialogs):
    a0, a1, s0, _s1 = research.ids
    dlg = new_dialog(ctx, qtbot)
    type_picker.answer([a0, s0], [a0, s0])
    dialogs.expect("ask", False, True)
    dlg.steps.pick_button.click()  # "ביטול": nothing changes, not even what was ticked anew
    assert titles(dlg) == ["הגדרת השאלה", "איסוף חומר"]
    dlg.steps.pick_button.click()
    assert titles(dlg) == ["הגדרת השאלה", "סקירת ספרות"]
    assert 'להסיר מהמשימה את השלב "איסוף חומר"' in dialogs.texts("ask")[0]


def test_a_cancelled_picker_changes_nothing(ctx, qtbot, research, type_picker):
    dlg = new_dialog(ctx, qtbot)
    type_picker.answer(None)
    dlg.steps.pick_button.click()
    assert titles(dlg) == ["הגדרת השאלה", "איסוף חומר"] and not dlg.steps.touched


# ------------------------------------------------------------------------------------------------ the menu "copy"


def test_copying_the_default_steps_adds_the_automatic_ones_with_their_ids(ctx, qtbot, research):
    dlg = new_dialog(ctx, qtbot)
    dlg.steps.set_steps([{"title": "איסוף חומר"}])  # typed by hand: it has the title of a default step
    dlg.steps.copy_action.trigger()
    assert titles(dlg) == ["איסוף חומר", "הגדרת השאלה"] and step_ids(dlg) == [None, research.ids[0]]
    dlg.steps.copy_action.trigger()  # nothing new the second time
    assert len(titles(dlg)) == 2


def test_copying_explains_when_every_default_step_is_only_suggested(ctx, qtbot, research, dialogs):
    ctx.repo.set_type_step_rows(research.type_id, [{"id": i, "title": t, "mode": "suggested"} for i, t in zip(
        research.ids, ("א", "ב", "ג", "ד"), strict=True)])
    dlg = new_dialog(ctx, qtbot)
    dialogs.expect("say")
    dlg.steps.copy_action.trigger()
    assert titles(dlg) == [] and "מוצעים בלבד" in dialogs.texts("say")[0] and "התאמת שלבים" in dialogs.texts("say")[0]


# ------------------------------------------------------------------------------------------------ the folder question


def collecting(base) -> str:
    return str(base / "מחקר חדש")


def test_a_new_task_with_a_folder_asks_and_makes_the_folder_of_a_step_with_its_formats(
    ctx, qtbot, research, dialogs, preview, base
):
    dlg = new_dialog(ctx, qtbot)
    dlg.folder.setText(str(base))
    dialogs.expect("choose", 0)  # "תצוגה מקדימה"
    preview.answer("create")
    dlg.save_button.click()

    question = dialogs.texts("choose")[0]
    assert question.startswith(QUESTION) and "איסוף חומר" in question and "חומרים" in question
    assert "הגדרת השאלה" not in question  # the first step has no folder name and no formats: nothing to ask about
    project, items, looks = preview.seen[0]
    assert project == str(base) and [item.name for item in items] == [base.name, "חומרים"]
    assert listing(base / "חומרים") == ["דוגמאות", "טופס איסוף.docx"]
    assert (base / "חומרים" / "דוגמאות" / "דוגמה.xlsx").read_bytes() == b"sample"  # a folder comes with what is in it
    task = ctx.repo.get_task(dlg.saved_ids[0])
    assert [s["documents"] for s in task["steps"]] == [[], [str(base / "חומרים")]]  # linked to its step, and saved
    assert [s["type_step_id"] for s in task["steps"]] == research.ids[:2]


def test_the_folder_name_can_be_changed_before_the_preview(ctx, qtbot, research, dialogs, preview, base):
    dlg = new_dialog(ctx, qtbot)
    dlg.folder.setText(str(base))
    dialogs.expect("choose", 1, 0)  # "שינוי שם התיקייה..." and, with the new name, "תצוגה מקדימה"
    dialogs.expect("ask_text", "  חומרי   גלם ")
    preview.answer("create")
    dlg.save_button.click()
    first, second = dialogs.texts("choose")
    assert "חומרים" in first and "חומרי גלם" in second and "חומרים" not in second  # asked again with the new name
    title, label, offered_name = dialogs.calls[1][1]  # (title, label, text) of ask_text
    assert label == 'שם התיקייה של השלב "איסוף חומר":' and offered_name == "חומרים"
    assert listing(base) == ["חומרי גלם"] and ctx.repo.get_task(dlg.saved_ids[0])["steps"][1]["documents"] == [
        str(base / "חומרי גלם")
    ]


def test_a_name_that_windows_cannot_use_is_made_safe_in_the_question(ctx, qtbot, research, dialogs, preview, base):
    dlg = new_dialog(ctx, qtbot)
    dlg.folder.setText(str(base))
    dialogs.expect("choose", 1, 0)
    dialogs.expect("ask_text", 'חומרים: "גלם"?')
    preview.answer("create")
    dlg.save_button.click()
    assert listing(base) == ["חומרים גלם"]  # the characters Windows cannot use are gone


def test_not_now_saves_the_task_and_makes_no_folder(ctx, qtbot, research, dialogs, base):
    for answer in (2, None):  # the third button, and Esc
        dlg = new_dialog(ctx, qtbot)
        dlg.folder.setText(str(base))
        dialogs.expect("choose", answer)
        dlg.save_button.click()
        assert dlg.saved_ids and listing(base) == []  # no preview was needed, no folder was made
        assert ctx.repo.get_task(dlg.saved_ids[0])["steps"][1]["documents"] == []


def test_going_back_from_the_preview_keeps_the_form_and_saves_nothing(ctx, qtbot, research, dialogs, preview, base):
    dlg = new_dialog(ctx, qtbot)
    dlg.folder.setText(str(base))
    dialogs.expect("choose", 0)
    preview.answer("back")
    dlg.save_button.click()
    assert dlg.saved_ids == [] and dlg.result() != dlg.DialogCode.Accepted and listing(base) == []
    dialogs.expect("choose", 0)
    preview.answer("skip")  # "שמירה בלי ליצור תיקיות"
    dlg.save_button.click()
    assert dlg.saved_ids and listing(base) == []


def test_a_task_without_a_folder_is_not_asked_about_the_folders_of_its_steps(ctx, qtbot, research, folder_asked):
    dlg = new_dialog(ctx, qtbot)
    dlg.save_button.click()  # the only question is the one about the folder of the task: "no folder"
    assert dlg.saved_ids and len(folder_asked) == 1


def test_only_a_new_task_is_asked(ctx, qtbot, research, base):
    dlg = new_dialog(ctx, qtbot)
    dlg.folder.setText(str(base))
    dlg.steps.set_steps([{"title": "איסוף חומר", "type_step_id": research.ids[1]}])
    task_id = ctx.repo.save_task({"title": "ישנה", "type_id": research.type_id, "folder": str(base)}, [],
                                 [{"title": "איסוף חומר", "type_step_id": research.ids[1]}])  # fmt: skip
    edit = new_dialog(ctx, qtbot, task_id=task_id)
    edit.save_button.click()  # no question, no preview: they would fail the test
    assert edit.saved_ids == [task_id] and listing(base) == []


def test_steps_with_no_folder_name_and_no_formats_are_never_asked_about(ctx, qtbot, dialogs, base):
    type_id = ctx.repo.add_item("task_type", "פשוט")
    ctx.repo.set_type_step_rows(type_id, [{"title": "א"}, {"title": "ב"}])
    dlg = new_dialog(ctx, qtbot, "פשוט")
    dlg.folder.setText(str(base))
    dlg.save_button.click()
    assert dlg.saved_ids and dialogs.calls == [] and listing(base) == []


def test_a_step_whose_folder_was_made_from_its_menu_is_not_asked_about_again_on_save(
    ctx, qtbot, research, dialogs, preview, base
):
    dlg = new_dialog(ctx, qtbot)
    dlg.folder.setText(str(base))
    dialogs.expect("choose", 0)
    preview.answer("create")
    trigger(dlg.steps.steps_menu(dlg.steps.list.item(1)), MAKE_FOLDER)
    assert dlg.steps.steps()[1]["documents"] == [str(base / "חומרים")]
    dlg.save_button.click()  # a second question or preview would fail the test
    assert dlg.saved_ids and len(preview.seen) == 1 and len(dialogs.texts("choose")) == 1


def test_the_checkbox_makes_the_numbered_folders_of_the_other_steps_only(ctx, qtbot, research, dialogs, preview, base):
    dlg = new_dialog(ctx, qtbot)
    dlg.folder.setText(str(base))
    dlg.make_folders.setChecked(True)
    preview.answer("create", "create")
    dialogs.expect("choose", 0)
    dlg.save_button.click()
    numbered, own = preview.seen
    assert [item.name for item in numbered[1]] == [base.name, "01_הגדרת השאלה"]  # "איסוף חומר" has its own folder
    assert [item.name for item in own[1]] == [base.name, "חומרים"]
    assert listing(base) == ["01_הגדרת השאלה", "חומרים"]
    assert [s["documents"] for s in ctx.repo.get_task(dlg.saved_ids[0])["steps"]] == [
        [str(base / "01_הגדרת השאלה")], [str(base / "חומרים")],
    ]  # fmt: skip
    assert listing(base / "חומרים") == ["דוגמאות", "טופס איסוף.docx"]  # the formats are copied once


def test_several_steps_are_asked_about_together_and_made_in_one_preview(ctx, qtbot, research, dialogs, preview, base):
    dlg = new_dialog(ctx, qtbot)
    dlg.steps.add_type_steps([row for row in dlg.steps.offered if row["id"] in research.ids[2:]])  # + 2 suggested
    dlg.folder.setText(str(base))
    dialogs.expect("choose", 0)
    preview.answer("create")
    dlg.save_button.click()
    question = dialogs.texts("choose")[0]
    assert question.startswith("ליצור תיקיות לשלבים האלה") and question.count("•") == 3
    assert [item.name for item in preview.seen[0][1]] == [base.name, "חומרים", "ספרות", "כתיבת דוח"]
    assert listing(base) == sorted(["חומרים", "ספרות", "כתיבת דוח"]) and listing(base / "כתיבת דוח") == ["תבנית דוח.docx"]
    assert [s["documents"] for s in ctx.repo.get_task(dlg.saved_ids[0])["steps"]] == [
        [], [str(base / "חומרים")], [str(base / "ספרות")], [str(base / "כתיבת דוח")],
    ]  # fmt: skip


def test_a_format_that_was_deleted_from_the_library_is_told_after_the_rest_was_made(
    ctx, qtbot, research, dialogs, preview, base
):
    library = step_formats.format_path(str(ctx.workspace.folder), f"{TYPE}\\איסוף חומר\\טופס איסוף.docx")
    os.remove(library)
    dlg = new_dialog(ctx, qtbot)
    dlg.folder.setText(str(base))
    dialogs.expect("choose", 0)
    dialogs.expect("say")
    preview.answer("create")
    dlg.save_button.click()
    assert listing(base / "חומרים") == ["דוגמאות"] and dlg.saved_ids
    assert "קבצי פורמט שלא הועתקו" in dialogs.texts("say")[0] and "טופס איסוף.docx" in dialogs.texts("say")[0]


# ------------------------------------------------------------------------------------------------ the menu of a step


def test_the_menu_of_a_step_offers_only_what_applies_to_it(ctx, qtbot, research):
    dlg = new_dialog(ctx, qtbot)
    dlg.steps.set_steps([
        {"title": "הגדרת השאלה", "type_step_id": research.ids[0]},  # a default step with no folder name, no formats
        {"title": "איסוף חומר", "type_step_id": research.ids[1]},
        {"title": "שלב שלי"},
        {"title": "כתיבת דוח", "type_step_id": research.ids[3]},
    ])  # fmt: skip
    own = ["שינוי שם", "הזזה למעלה", "הזזה למטה", "הסרת השלב"]
    copy = ["העתק שלבי ברירת מחדל של סוג המשימה"]
    menus = [texts(dlg.steps.steps_menu(dlg.steps.list.item(row))) for row in range(4)]
    assert menus[0] == [*own, *copy] and menus[2] == [*own, *copy]
    assert menus[1] == [*own, "הצגת קובץ בתיקייה", MAKE_FOLDER, *copy]  # two formats: a list of them
    assert menus[3] == [*own, "הצגת הקובץ בתיקייה", MAKE_FOLDER, *copy]  # one format: the action itself


def test_a_step_with_its_folder_linked_in_the_task_folder_can_open_it(ctx, qtbot, research, monkeypatch, base):
    dlg = new_dialog(ctx, qtbot)
    dlg.folder.setText(str(base))
    other = str(base.parent / "אחר" / "חומרים")  # a folder of the same name somewhere else is not its folder
    dlg.steps.set_steps([{"title": "איסוף חומר", "type_step_id": research.ids[1], "documents": [other]}])
    assert "פתיחת התיקייה" not in texts(dlg.steps.steps_menu(dlg.steps.list.item(0)))
    dlg.steps.set_steps([{"title": "איסוף חומר", "type_step_id": research.ids[1],
                          "documents": [other, str(base / "חומרים")]}])  # fmt: skip
    opened = []
    monkeypatch.setattr(widgets, "open_folder_in_explorer", lambda parent, path: opened.append(path))
    menu = dlg.steps.steps_menu(dlg.steps.list.item(0))
    assert "פתיחת התיקייה" in texts(menu)
    trigger(menu, "פתיחת התיקייה")
    assert opened == [str(base / "חומרים")]


def test_a_format_in_the_menu_shows_the_folder_of_the_copy_in_the_library_and_is_never_opened(
    ctx, qtbot, research, monkeypatch
):
    dlg = new_dialog(ctx, qtbot)
    dlg.steps.set_steps([{"title": "כתיבת דוח", "type_step_id": research.ids[3]},
                         {"title": "איסוף חומר", "type_step_id": research.ids[1]}])  # fmt: skip
    opened = []
    monkeypatch.setattr(widgets, "open_folder_in_explorer", lambda parent, path: opened.append(path))
    library = str(ctx.workspace.folder / "פורמטים")
    trigger(dlg.steps.steps_menu(dlg.steps.list.item(0)), "הצגת הקובץ בתיקייה")
    menu = dlg.steps.steps_menu(dlg.steps.list.item(1))  # kept: the submenu goes with it
    several = next(a for a in menu.actions() if a.text() == "הצגת קובץ בתיקייה")  # kept: the submenu goes with it
    submenu = several.menu()
    assert [a.text() for a in submenu.actions()] == [widgets.ltr("טופס איסוף.docx"), widgets.ltr("דוגמאות")]
    submenu.actions()[1].trigger()
    assert opened == [os.path.join(library, TYPE, "כתיבת דוח", "תבנית דוח.docx"), os.path.join(library, TYPE, "איסוף חומר", "דוגמאות")]


def test_the_menu_makes_the_folder_of_a_step_of_an_existing_task(ctx, qtbot, research, dialogs, preview, base):
    task_id = ctx.repo.save_task({"title": "ישנה", "type_id": research.type_id, "folder": str(base)}, [],
                                 [{"title": "כתיבת דוח", "type_step_id": research.ids[3]}])  # fmt: skip
    dlg = new_dialog(ctx, qtbot, task_id=task_id)
    dialogs.expect("choose", 0)
    preview.answer("create")
    trigger(dlg.steps.steps_menu(dlg.steps.list.item(0)), MAKE_FOLDER)
    assert listing(base / "כתיבת דוח") == ["תבנית דוח.docx"]
    assert dlg.steps.steps()[0]["documents"] == [str(base / "כתיבת דוח")]  # linked in the form: saved with the task
    assert ctx.repo.get_task(task_id)["steps"][0]["documents"] == []
    dlg.save_button.click()
    assert ctx.repo.get_task(task_id)["steps"][0]["documents"] == [str(base / "כתיבת דוח")]
    assert "פתיחת התיקייה" in texts(dlg.steps.steps_menu(dlg.steps.list.item(0)))  # and it can be opened now


def test_the_menu_says_that_the_task_needs_a_folder(ctx, qtbot, research, dialogs):
    task_id = ctx.repo.save_task({"title": "בלי תיקייה", "type_id": research.type_id}, [],
                                 [{"title": "כתיבת דוח", "type_step_id": research.ids[3]}])  # fmt: skip
    dlg = new_dialog(ctx, qtbot, task_id=task_id)
    dialogs.expect("say")
    trigger(dlg.steps.steps_menu(dlg.steps.list.item(0)), MAKE_FOLDER)
    assert "צריכה להיות תיקייה למשימה" in dialogs.texts("say")[0] and dlg.steps.steps()[0]["documents"] == []


# ------------------------------------------------------------------------------------------------ type_folders


def test_the_folder_a_default_step_offers_is_its_name_or_its_title(research):
    rows = {"folder_name": "חומרים", "title": "איסוף חומר", "formats": []}
    assert type_folders.folder_name(rows) == "חומרים"
    assert type_folders.folder_name({"folder_name": "", "title": 'כתיבת: דוח?', "formats": [{"rel_path": "x"}]}) == "כתיבת דוח"


def test_every_step_made_from_a_default_step_with_something_to_make_is_an_owner():
    rows = {
        1: {"title": "א", "folder_name": "", "formats": []},
        2: {"title": "ב", "folder_name": "תיקייה", "formats": []},
        3: {"title": "ג", "folder_name": "", "formats": [{"rel_path": "x"}]},
    }
    steps = [{"type_step_id": 1}, {"type_step_id": 2}, {"type_step_id": None}, {"type_step_id": 3}, {"type_step_id": 9},
             {"type_step_id": 2, "kind": "folder"}]  # fmt: skip
    assert [index for index, _row in type_folders.owners(steps, rows)] == [1, 3]


def test_a_linked_folder_is_a_document_of_the_step_directly_inside_the_task_folder():
    row = {"title": "ב", "folder_name": "חומרים", "formats": []}
    task = "C:\\עבודה\\משימה"
    assert type_folders.linked_folder([task + "\\חומרים"], row, task) == task + "\\חומרים"
    assert type_folders.linked_folder([task.lower() + "/חומרים/"], row, task) == task.lower() + "\\חומרים"
    for documents in ([], [task + "\\אחר"], [task + "\\חומרים\\קובץ.docx"], ["D:\\משימה\\חומרים"], [task + "\\חומרים.docx"]):
        assert type_folders.linked_folder(documents, row, task) == ""
    assert type_folders.linked_folder([task + "\\חומרים"], row, "") == ""
