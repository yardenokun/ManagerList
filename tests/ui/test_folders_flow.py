"""The folders of a task on disk: the checkbox of the task dialog, the preview, the numbered folder of every step with
its explanation file and formats, the retry that makes only what is missing, choosing an existing project folder
(its numbered folders are linked to the steps), the preview dialog itself. Everything happens in tmp_path; the
preview and the message boxes are patched (see conftest), the real preview is driven through `modal`."""

from __future__ import annotations

import os
from datetime import date

import pytest
from PySide6.QtCore import Qt

from manager_ist import catalog, folders, formats
from manager_ist.ui import folders_dialog, task_dialog, widgets
from manager_ist.ui.folders_dialog import FoldersDialog, Review
from manager_ist.ui.task_dialog import TaskDialog
from manager_ist.ui.widgets import ltr, path_text

PROJECT = "ניהול פרויקט"
ENG = catalog.ENGINEERING
STAGES = [e for e in catalog.CATALOGS[ENG].entries if not e.folder]
STAGE_DIRS = [catalog.folder_name(e) for e in STAGES]  # "01_ייזום הפרויקט" ... "12_סיכום וסגירת הפרויקט"
REAL_CHOOSE = widgets.choose  # taken before the `dialogs` fixture replaces it: one test drives the real message box


class Preview:
    """Stands in for the preview dialog (a modal one): `preview.answer("create")` makes the next preview create
    every folder it can (`only` = the step indexes to keep), "skip" saves without folders, "back" returns to the
    form. `preview.seen` lists (project, items, looks) and `preview.notices` the notice line of each preview; a
    preview nobody answered fails the test."""

    def __init__(self, monkeypatch):
        self.seen: list[tuple] = []
        self.notices: list[str] = []
        self._answers: list[tuple] = []
        monkeypatch.setattr(folders_dialog, "review", self._review)

    def answer(self, mode: str, only: set[int] | None = None) -> None:
        self._answers.append((mode, only))

    def _review(self, parent, project, items, looks, notice="") -> Review:
        self.seen.append((project, items, looks))
        self.notices.append(notice)
        if not self._answers:
            pytest.fail(f"unexpected preview of {project}")
        mode, only = self._answers.pop(0)
        usable = {i.index for i, look in zip(items, looks, strict=True) if look.state in ("new", "exists")}
        if mode != "create":
            return Review(mode, frozenset())
        return Review(mode, frozenset({-1} | (usable if only is None else only & usable)))


@pytest.fixture
def preview(monkeypatch) -> Preview:
    return Preview(monkeypatch)


@pytest.fixture
def base(tmp_path):
    """Where the projects of a test are made (tmp_path itself holds the workspace)."""
    folder = tmp_path / "תיקיית עבודה"
    folder.mkdir()
    return folder


def dialog_for(ctx, qtbot, title: str = "מערכת מדידה", type_name: str = PROJECT, task_id=None) -> TaskDialog:
    ctx.set_today(date(2026, 12, 10))
    dlg = TaskDialog(ctx, task_id)
    qtbot.addWidget(dlg)
    if task_id is None:
        dlg.title.setText(title)
        dlg.combos["type_id"].setCurrentIndex(dlg.combos["type_id"].findText(type_name))
    return dlg


def documents(dlg) -> list[list[str]]:
    return [step["documents"] for step in dlg.steps.steps()]


def listing(path) -> list[str]:
    return sorted(os.listdir(path))


# ------------------------------------------------------------------------------------------------ the checkbox


def test_the_box_is_in_the_form_and_starts_off(ctx, qtbot):
    dlg = dialog_for(ctx, qtbot)
    assert not dlg.make_folders.isChecked() and dlg.make_folders.text() == "יצירת תיקיות לפרויקט ולכל שלב"
    assert "קבצים קיימים לא נדרסים" in dlg.make_folders.toolTip()


def test_the_box_is_off_again_for_the_next_task(ctx, qtbot, dialogs, preview, base):
    dlg = dialog_for(ctx, qtbot)
    dlg.make_folders.setChecked(True)
    dialogs.expect("pick_folder", str(base))
    preview.answer("skip")
    dlg.save_more_button.click()
    assert len(dlg.saved_ids) == 1 and not dlg.make_folders.isChecked()


def test_ticking_the_box_makes_the_project_folder_and_a_folder_for_every_step(ctx, qtbot, dialogs, preview, base,
                                                                              folder_asked):
    dlg = dialog_for(ctx, qtbot)
    dlg.make_folders.setChecked(True)
    dialogs.expect("pick_folder", str(base))
    preview.answer("create")
    dlg.save_button.click()

    project = base / "מערכת מדידה"
    assert dlg.result() == dlg.DialogCode.Accepted and folder_asked == []  # the folder is made: nothing to ask
    assert listing(project) == sorted(STAGE_DIRS)
    seen_project, items, looks = preview.seen[0]
    assert seen_project == str(project) and len(items) == 13 and {look.state for look in looks} == {"new"}
    library = ctx.workspace.folder / formats.LIBRARY_NAME
    assert library.is_dir() and preview.notices == [""]  # made the first time, with its starter files; nothing to warn of
    for entry, name in zip(STAGES, STAGE_DIRS, strict=True):
        stage = project / name
        text = (stage / folders.README_STAGE).read_text(encoding="utf-8-sig")
        assert f"הסבר על השלב: {catalog.title(entry)}" in text and entry.does in text
        ready = [path.name for path in (library / PROJECT / name).iterdir() if path.is_file()]  # of the library
        assert listing(stage) == sorted([folders.README_STAGE, *ready])  # the explanation and every ready format
    assert any(path.name.endswith("(SOW).docx") for path in (project / "04_מפרט ותוכנית עבודה").iterdir())
    task = ctx.repo.get_task(dlg.saved_ids[0])
    assert task["folder"] == str(project)
    assert [s["documents"] for s in task["steps"]] == [[str(project / name)] for name in STAGE_DIRS]


def test_only_the_ticked_steps_get_a_folder_and_a_link(ctx, qtbot, dialogs, preview, base):
    dlg = dialog_for(ctx, qtbot)
    dlg.make_folders.setChecked(True)
    dialogs.expect("pick_folder", str(base))
    preview.answer("create", only={0, 3})
    dlg.save_button.click()
    project = base / "מערכת מדידה"
    assert listing(project) == sorted([STAGE_DIRS[0], STAGE_DIRS[3]])
    saved = [s["documents"] for s in ctx.repo.get_task(dlg.saved_ids[0])["steps"]]
    assert saved[0] == [str(project / STAGE_DIRS[0])] and saved[3] == [str(project / STAGE_DIRS[3])]
    assert sum(bool(docs) for docs in saved) == 2


def test_saving_without_folders_makes_nothing_and_asks_the_usual_question(ctx, qtbot, dialogs, preview, base,
                                                                          folder_asked):
    dlg = dialog_for(ctx, qtbot)
    dlg.make_folders.setChecked(True)
    dialogs.expect("pick_folder", str(base))
    preview.answer("skip")
    dlg.save_button.click()
    assert dlg.saved_ids and listing(base) == [] and len(folder_asked) == 1
    assert ctx.repo.get_task(dlg.saved_ids[0])["folder"] == ""


def test_going_back_from_the_preview_keeps_the_form_and_makes_nothing(ctx, qtbot, dialogs, preview, base):
    dlg = dialog_for(ctx, qtbot)
    dlg.make_folders.setChecked(True)
    dialogs.expect("pick_folder", str(base))
    preview.answer("back")
    dlg.save_button.click()
    assert dlg.saved_ids == [] and dlg.result() != dlg.DialogCode.Accepted
    assert listing(base) == [] and dlg.make_folders.isChecked() and dlg.folder.text() == ""


def test_a_cancelled_folder_picker_shows_no_preview(ctx, qtbot, dialogs, preview):
    dlg = dialog_for(ctx, qtbot)
    dlg.make_folders.setChecked(True)
    dialogs.expect("pick_folder", None)
    dlg.save_button.click()
    assert preview.seen == [] and dlg.saved_ids == []


def test_the_box_needs_a_title_like_every_save(ctx, qtbot, preview):
    dlg = dialog_for(ctx, qtbot, title="")
    dlg.make_folders.setChecked(True)
    dlg.save_button.click()
    assert preview.seen == [] and dlg.message.text() == "שם המשימה הוא שדה חובה"


def test_a_folder_in_the_field_is_the_project_folder_and_is_not_asked_for_again(ctx, qtbot, dialogs, preview, base):
    existing = base / "הפרויקט שלי"
    existing.mkdir()
    (existing / "קובץ שלי.txt").write_text("x", encoding="utf-8")
    dlg = dialog_for(ctx, qtbot)
    dlg.folder.setText(str(existing))
    dlg.make_folders.setChecked(True)
    preview.answer("create")
    dlg.save_button.click()
    assert dialogs.calls == [] and preview.seen[0][2][0].state == "exists"  # no picker: the folder is the project
    assert listing(existing) == sorted([*STAGE_DIRS, "קובץ שלי.txt"])
    assert (existing / "קובץ שלי.txt").read_text(encoding="utf-8") == "x"


def test_steps_typed_by_hand_get_numbered_folders_without_an_explanation(ctx, qtbot, dialogs, preview, base):
    dlg = dialog_for(ctx, qtbot, type_name="משימה כללית")
    dlg.steps.set_steps([{"title": "ניסוי א"}, {"title": "ניסוי ב / ג"}])
    dlg.make_folders.setChecked(True)
    dialogs.expect("pick_folder", str(base))
    preview.answer("create")
    dlg.save_button.click()
    project = base / "מערכת מדידה"
    assert listing(project) == ["01_ניסוי א", "02_ניסוי ב ג"]
    assert listing(project / "01_ניסוי א") == [] and listing(project / "02_ניסוי ב ג") == []
    saved = [s["documents"] for s in ctx.repo.get_task(dlg.saved_ids[0])["steps"]]
    assert saved == [[str(project / "01_ניסוי א")], [str(project / "02_ניסוי ב ג")]]


def test_a_task_without_steps_gets_only_its_project_folder(ctx, qtbot, dialogs, preview, base):
    dlg = dialog_for(ctx, qtbot, type_name="משימה כללית")
    dlg.make_folders.setChecked(True)
    dialogs.expect("pick_folder", str(base))
    preview.answer("create")
    dlg.save_button.click()
    assert listing(base) == ["מערכת מדידה"] and listing(base / "מערכת מדידה") == []
    assert ctx.repo.get_task(dlg.saved_ids[0])["folder"] == str(base / "מערכת מדידה")


# ------------------------------------------------------------------------------------------------ again and failures


def test_ticking_the_box_again_makes_only_what_is_missing_and_never_overwrites(ctx, qtbot, dialogs, preview, base):
    first = dialog_for(ctx, qtbot)
    first.make_folders.setChecked(True)
    dialogs.expect("pick_folder", str(base))
    preview.answer("create")
    first.save_button.click()
    project = base / "מערכת מדידה"
    mine = project / STAGE_DIRS[3] / folders.README_STAGE
    mine.write_text("הערות שלי", encoding="utf-8")  # the owner edited an explanation
    removed = project / STAGE_DIRS[1] / folders.README_STAGE
    removed.unlink()  # and deleted another file
    extra = project / "תיקייה של המשתמש"
    extra.mkdir()
    task_id = first.saved_ids[0]

    second = dialog_for(ctx, qtbot, task_id=task_id)
    second.make_folders.setChecked(True)
    preview.answer("create")
    second.save_button.click()
    _project, _items, looks = preview.seen[1]
    assert looks[0].state == "exists" and looks[2].adds == (folders.README_STAGE,)  # only what is missing
    assert looks[4].adds == () and looks[4].state == "exists"
    assert mine.read_text(encoding="utf-8") == "הערות שלי"  # never overwritten
    assert removed.exists()  # the missing file is made again
    assert extra.is_dir()  # nothing else is touched or deleted
    assert second.result() == second.DialogCode.Accepted
    saved = ctx.repo.get_task(task_id)["steps"]
    assert all(len(step["documents"]) == 1 for step in saved)  # linked once, not twice


def test_a_failing_folder_is_reported_and_the_next_save_makes_only_that_one(ctx, qtbot, dialogs, preview, base,
                                                                           monkeypatch):
    broken = {"on": True}
    real_mkdir = os.mkdir

    def mkdir(path, *args, **kwargs):
        if broken["on"] and str(path).endswith(STAGE_DIRS[4]):
            raise PermissionError(5, "Access is denied")
        return real_mkdir(path, *args, **kwargs)

    monkeypatch.setattr(folders.os, "mkdir", mkdir)
    dlg = dialog_for(ctx, qtbot)
    dlg.make_folders.setChecked(True)
    dialogs.expect("pick_folder", str(base))
    dialogs.expect("error")
    preview.answer("create")
    dlg.save_button.click()
    project = base / "מערכת מדידה"
    assert dlg.saved_ids == [] and dlg.result() != dlg.DialogCode.Accepted  # the form stays
    assert ltr(STAGE_DIRS[4]) in dialogs.texts("error")[0] and "ייווצר רק החסר" in dialogs.texts("error")[0]
    assert dlg.folder.text() == str(project) and len(listing(project)) == 11  # what was made is linked
    assert sum(bool(docs) for docs in documents(dlg)) == 11 and documents(dlg)[4] == []

    broken["on"] = False
    preview.answer("create")
    dlg.save_button.click()
    assert dlg.result() == dlg.DialogCode.Accepted and listing(project) == sorted(STAGE_DIRS)
    assert [look.state for look in preview.seen[1][2]].count("new") == 1  # only the missing one is new
    assert all(len(docs) == 1 for docs in documents(dlg))


def test_a_project_folder_that_cannot_be_made_gives_one_error_and_no_other_folder(
    ctx, qtbot, dialogs, preview, base, monkeypatch
):
    project = base / "מערכת מדידה"

    def guarded(real):
        def make(path, *args, **kwargs):
            if os.path.normcase(str(path)) == os.path.normcase(str(project)):
                raise PermissionError(5, "Access is denied")
            return real(path, *args, **kwargs)

        return make

    monkeypatch.setattr(folders.os, "makedirs", guarded(os.makedirs))
    monkeypatch.setattr(folders.os, "mkdir", guarded(os.mkdir))
    dlg = dialog_for(ctx, qtbot)
    dlg.make_folders.setChecked(True)
    dialogs.expect("pick_folder", str(base))
    dialogs.expect("error")  # a second error box would fail the test: it is ONE message
    preview.answer("create")
    dlg.save_button.click()
    text = dialogs.texts("error")[0]
    assert text.startswith("תיקיית המשימה לא נוצרה, ולכן לא נוצרה שום תיקייה") and "Access is denied" in text
    assert "קושר" not in text and len(text.splitlines()) <= 3  # not "what was made is linked", not 13 repeated lines
    assert listing(base) == [] and dlg.folder.text() == "" and not any(documents(dlg)) and dlg.saved_ids == []


def test_when_only_step_folders_fail_the_message_says_what_was_made_is_linked(
    ctx, qtbot, dialogs, preview, base, monkeypatch
):
    real_mkdir = os.mkdir
    project = base / "מערכת מדידה"

    def mkdir(path, *args, **kwargs):
        if os.path.dirname(str(path)) == str(project):
            raise PermissionError(5, "Access is denied")
        return real_mkdir(path, *args, **kwargs)

    monkeypatch.setattr(folders.os, "mkdir", mkdir)
    dlg = dialog_for(ctx, qtbot)
    dlg.make_folders.setChecked(True)
    dialogs.expect("pick_folder", str(base))
    dialogs.expect("error")
    preview.answer("create")
    dlg.save_button.click()
    text = dialogs.texts("error")[0]
    assert text.startswith("לא הכול נוצר. מה שנוצר קושר למשימה") and "שום תיקייה" not in text
    assert text.count("•") == 12 and dlg.folder.text() == str(project) and listing(project) == []  # the project is made


def test_a_file_where_the_project_folder_should_be_blocks_the_creation(ctx, qtbot, dialogs, preview, base):
    document = base / "ישן.docx"
    document.write_text("x", encoding="utf-8")
    dlg = dialog_for(ctx, qtbot)
    dlg.folder.setText(str(document))  # an old task that links a document
    dlg.make_folders.setChecked(True)
    preview.answer("back")
    dlg.save_button.click()
    assert preview.seen[0][2][0].state == "file" and listing(base) == ["ישן.docx"]
    assert document.read_text(encoding="utf-8") == "x"


def test_a_relative_path_in_the_field_is_reported_not_made(ctx, qtbot, dialogs, preview, base, monkeypatch):
    monkeypatch.chdir(base)
    dlg = dialog_for(ctx, qtbot)
    dlg.folder.setText("תיקייה יחסית")
    dlg.make_folders.setChecked(True)
    dialogs.expect("error")
    dlg.save_button.click()
    text = dialogs.texts("error")[0]
    assert "נתיב תיקיית הפרויקט חייב להיות מלא" in text and path_text("תיקייה יחסית") in text  # not behind "details"
    assert "details" not in dialogs.calls[-1][2] and listing(base) == []
    assert preview.seen == [] and dlg.saved_ids == []


def test_a_system_error_while_preparing_is_in_the_details_and_the_path_is_isolated(
    ctx, qtbot, dialogs, preview, base, monkeypatch
):
    def refuse(*_args):
        raise PermissionError(5, "Access is denied")

    monkeypatch.setattr(task_dialog, "_inspect", refuse)
    project = base / "הפרויקט שלי"
    dlg = dialog_for(ctx, qtbot)
    dlg.folder.setText(str(project))
    dlg.make_folders.setChecked(True)
    dialogs.expect("error")
    dlg.save_button.click()
    text, details = dialogs.texts("error")[0], dialogs.calls[-1][2]["details"]
    assert path_text(str(project)) in text and "Access is denied" not in text  # the raw OS text is only in the details
    assert details == "[Errno 5] Access is denied" and preview.seen == [] and dlg.saved_ids == []


def refuse_the_library(monkeypatch, error: OSError | None = None) -> OSError:
    error = error or PermissionError(5, "Access is denied")

    def refused(_folder):
        raise error

    monkeypatch.setattr(formats, "ensure_library", refused)
    return error


def test_a_workspace_that_cannot_hold_the_library_still_makes_the_folders(ctx, qtbot, dialogs, preview, base,
                                                                          monkeypatch):
    refuse_the_library(monkeypatch)
    dlg = dialog_for(ctx, qtbot)
    dlg.make_folders.setChecked(True)
    dialogs.expect("pick_folder", str(base))
    preview.answer("create")
    dlg.save_button.click()
    project = base / "מערכת מדידה"
    assert listing(project) == sorted(STAGE_DIRS) and listing(project / STAGE_DIRS[0]) == [folders.README_STAGE]
    assert preview.notices == [
        f"ספריית הפורמטים אינה זמינה ({ltr('[Errno 5] Access is denied')}), לכן ייווצרו רק קבצי ההסבר"]


def test_the_path_in_the_text_of_the_library_failure_keeps_its_hebrew_folder_order(
    ctx, qtbot, dialogs, preview, base, monkeypatch
):
    error = refuse_the_library(monkeypatch, PermissionError(5, "Access is denied", r"D:\סביבות עבודה\ראשית\פורמטים"))
    dlg = dialog_for(ctx, qtbot)
    dlg.make_folders.setChecked(True)
    dialogs.expect("pick_folder", str(base))
    preview.answer("back")
    dlg.save_button.click()
    assert preview.notices == [f"ספריית הפורמטים אינה זמינה ({path_text(str(error))}), לכן ייווצרו רק קבצי ההסבר"]
    assert "\\\u200e" in preview.notices[0]  # a left-to-right mark after every backslash: no folder name is turned around


def test_the_preview_says_visibly_why_no_formats_are_offered(ctx, qtbot, dialogs, base, monkeypatch, modal):
    refuse_the_library(monkeypatch)
    dlg = dialog_for(ctx, qtbot)
    dlg.make_folders.setChecked(True)
    dialogs.expect("pick_folder", str(base))
    seen = []

    def look(dialog):  # the REAL preview is open
        seen.append((dialog.notice.text(), dialog.notice.isVisibleTo(dialog), dialog.create_button.isEnabled()))
        dialog.create_button.click()

    modal(look)
    dlg.save_button.click()
    text, visible, can_create = seen[0]
    assert visible and can_create and "ספריית הפורמטים אינה זמינה" in text and "[Errno 5] Access is denied" in text
    assert text.endswith("לכן ייווצרו רק קבצי ההסבר") and ltr("[Errno 5] Access is denied") in text
    assert dlg.result() == dlg.DialogCode.Accepted and listing(base / "מערכת מדידה" / STAGE_DIRS[0]) == [
        folders.README_STAGE]  # the user can still create the folders


def test_inspect_gives_the_text_of_a_library_failure_and_nothing_when_there_was_none(tmp_path, monkeypatch):
    project = str(tmp_path / "פרויקט")
    items, looks, failure = task_dialog._inspect(str(tmp_path), folders.plan, project, [], "")
    assert failure == "" and len(items) == len(looks) == 1 and (tmp_path / formats.LIBRARY_NAME).is_dir()
    refuse_the_library(monkeypatch, PermissionError(5, "Access is denied"))
    assert task_dialog._inspect(str(tmp_path), folders.plan, project, [], "")[2] == "[Errno 5] Access is denied"
    refuse_the_library(monkeypatch, OSError())  # an error without text must still count as a failure
    assert task_dialog._inspect(str(tmp_path), folders.plan, project, [], "")[2] == "OSError"


def test_the_disk_is_not_touched_until_the_preview_is_confirmed(ctx, qtbot, dialogs, preview, base, monkeypatch):
    dlg = dialog_for(ctx, qtbot)
    dlg.make_folders.setChecked(True)
    dialogs.expect("pick_folder", str(base))
    on_disk = []
    answer = preview._review

    def watching(parent, project, items, looks, notice=""):
        on_disk.append(listing(base))  # the preview is open: nothing exists yet
        return answer(parent, project, items, looks, notice)

    monkeypatch.setattr(folders_dialog, "review", watching)
    preview.answer("back")
    dlg.save_button.click()
    assert on_disk == [[]] and listing(base) == []
    assert (ctx.workspace.folder / formats.LIBRARY_NAME).is_dir()  # the one thing made for the preview: the formats


def test_a_title_that_cannot_make_a_folder_name_asks_for_a_name_before_the_picker(ctx, qtbot, dialogs, preview):
    dlg = dialog_for(ctx, qtbot, title="???")  # every character is one that Windows forbids in a name
    dlg.make_folders.setChecked(True)
    dlg.save_button.click()
    assert dialogs.calls == [] and preview.seen == [] and dlg.saved_ids == []  # no picker: its folder would be the parent
    assert "יש לתת שם למשימה" in dlg.message.text()


def test_a_folder_whose_files_failed_is_still_linked_and_the_next_save_adds_the_files(
    ctx, qtbot, dialogs, preview, base, monkeypatch
):
    real, failing = folders._copy, {"on": True}

    def copy(source, path):
        if failing["on"]:
            raise PermissionError(5, "Access is denied")
        return real(source, path)

    monkeypatch.setattr(folders, "_copy", copy)
    dlg = dialog_for(ctx, qtbot)
    dlg.make_folders.setChecked(True)
    dialogs.expect("pick_folder", str(base))
    dialogs.expect("error")
    preview.answer("create")
    dlg.save_button.click()
    project = base / "מערכת מדידה"
    sow = project / "04_מפרט ותוכנית עבודה"
    assert dlg.saved_ids == [] and "לא הכול נוצר" in dialogs.texts("error")[0]
    assert listing(sow) == [folders.README_STAGE] and documents(dlg)[3] == [str(sow)]  # the folder is linked as it is there

    failing["on"] = False
    preview.answer("create")
    dlg.save_button.click()
    assert dlg.result() == dlg.DialogCode.Accepted and len(listing(sow)) > 1 and documents(dlg)[3] == [str(sow)]


def test_formats_that_were_not_copied_are_told_after_the_folders_are_made(
    ctx, qtbot, dialogs, preview, base, monkeypatch
):
    monkeypatch.setattr(folders, "_MAX_BYTES", 10)  # every starter format is "too big"
    dlg = dialog_for(ctx, qtbot)
    dlg.make_folders.setChecked(True)
    dialogs.expect("pick_folder", str(base))
    dialogs.expect("say")
    preview.answer("create")
    dlg.save_button.click()
    assert dlg.result() == dlg.DialogCode.Accepted  # not an error: the task is saved
    assert "קבצי פורמט שלא הועתקו" in dialogs.texts("say")[0] and f"• {ltr(STAGE_DIRS[3])}:" in dialogs.texts("say")[0]
    assert listing(base / "מערכת מדידה" / STAGE_DIRS[3]) == [folders.README_STAGE]


# ------------------------------------------------------------------------------------------------ an existing folder


def numbered(root, *names: str):
    root.mkdir(exist_ok=True)
    for name in names:
        (root / name).mkdir()
    return root


def test_choosing_an_existing_project_folder_links_its_numbered_folders(ctx, qtbot, dialogs, base):
    root = numbered(base / "קיים", "01_ייזום הפרויקט", "05_רכש", "99_נוסף", "תמונות")
    (root / "07_קובץ.txt").write_text("x", encoding="utf-8")  # a file is not a step folder
    dlg = dialog_for(ctx, qtbot)
    dialogs.expect("pick_folder", str(root))
    dialogs.expect("choose", 0)
    dlg.browse_action.trigger()
    question = dialogs.texts("choose")[0]
    assert "01_ייזום הפרויקט" in question and "05_רכש" in question and "99_נוסף" in question
    assert "תמונות" not in question and "07_קובץ" not in question
    assert dlg.folder.text() == str(root)
    steps = {s["title"]: s["documents"] for s in dlg.steps.steps()}
    assert steps["01 ייזום הפרויקט"] == [str(root / "01_ייזום הפרויקט")]
    assert steps["05 רכש והתקשרויות"] == [str(root / "05_רכש")]  # matched by the number of its guide entry
    assert steps["נוסף"] == [str(root / "99_נוסף")]  # a step of its own, named like the folder
    assert sum(bool(docs) for docs in steps.values()) == 3 and len(steps) == 13


def test_many_found_folders_are_listed_in_part_and_the_question_stays_in_the_real_box(
    ctx, qtbot, dialogs, base, monkeypatch, modal
):
    names = [f"{number:02d}_תיקייה {number}" for number in range(1, 18)]
    root = numbered(base / "קיים", *names)
    dlg = dialog_for(ctx, qtbot, type_name="משימה כללית")  # no guide: every folder would be a new step
    monkeypatch.setattr(widgets, "choose", REAL_CHOOSE)  # this test reads what the real message box shows
    dialogs.expect("pick_folder", str(root))
    boxes = []

    def answer(box):
        boxes.append((box.text(), box.detailedText()))
        next(button for button in box.buttons() if button.text() == "ללא קישור").click()

    modal(answer)
    dlg.browse_action.trigger()
    text, details = boxes[0]
    assert text.endswith("לקשר אותן לשלבי המשימה?") and details == ""  # the question is not cut off
    assert text.count("•") == 10 and "ועוד 7" in text and ltr(names[0]) in text and ltr(names[10]) not in text
    assert dlg.folder.text() == str(root) and not any(documents(dlg))


def test_a_found_folder_numbered_like_a_removed_stage_brings_that_stage_back(ctx, qtbot, dialogs, base):
    root = numbered(base / "קיים", "05_רכש")
    dlg = dialog_for(ctx, qtbot)
    dlg.steps.list.takeItem(4)  # "05" is not in the task any more
    assert len(dlg.steps.steps()) == 11
    dialogs.expect("pick_folder", str(root))
    dialogs.expect("choose", 0)
    dlg.browse_action.trigger()
    stage = dlg.steps.steps()[4]  # back in its place in the order of the guide
    assert stage["title"] == "05 רכש והתקשרויות" and stage["ref"] == f"{ENG}/05"
    assert stage["documents"] == [str(root / "05_רכש")]


def test_the_question_at_save_time_saves_the_folder_and_the_steps_it_linked(ctx, qtbot, dialogs, base):
    root = numbered(base / "קיים", "02_אפיון ודרישות")
    dlg = dialog_for(ctx, qtbot)  # no folder and no document: saving asks whether the task has a folder
    dialogs.expect("choose", 0)  # an existing folder
    dialogs.expect("pick_folder", str(root))
    dialogs.expect("ask", True)  # link its numbered folder to the step
    dlg.save_button.click()
    task = ctx.repo.get_task(dlg.saved_ids[0])
    assert task["folder"] == str(root)
    assert [s["documents"] for s in task["steps"]][1] == [str(root / "02_אפיון ודרישות")]  # saved, not only shown


def test_choosing_the_same_folder_again_after_renaming_its_step_adds_no_second_step(ctx, qtbot, dialogs, base):
    root = numbered(base / "קיים", "50_אחר")
    dlg = dialog_for(ctx, qtbot)
    dialogs.expect("pick_folder", str(root), str(root))
    dialogs.expect("choose", 0)
    dlg.browse_action.trigger()
    assert [s["title"] for s in dlg.steps.steps()][-1] == "אחר" and len(dlg.steps.steps()) == 13
    dlg.steps.list.item(12).setText("שם אחר")  # the step made for the folder is renamed
    dlg.browse_action.trigger()  # nothing is asked: the folder has its step already
    assert len(dlg.steps.steps()) == 13 and len(dialogs.texts("choose")) == 1


def test_linking_only_to_the_existing_steps_adds_no_step(ctx, qtbot, dialogs, base):
    root = numbered(base / "קיים", "02_אפיון", "50_אחר")
    dlg = dialog_for(ctx, qtbot)
    dialogs.expect("pick_folder", str(root))
    dialogs.expect("choose", 1)
    dlg.browse_action.trigger()
    steps = dlg.steps.steps()
    assert len(steps) == 12 and steps[1]["documents"] == [str(root / "02_אפיון")]
    assert sum(bool(s["documents"]) for s in steps) == 1


@pytest.mark.parametrize("answer", [2, None])
def test_declining_the_link_changes_no_step(ctx, qtbot, dialogs, base, answer):
    root = numbered(base / "קיים", "02_אפיון", "50_אחר")  # one of them needs a step of its own: a three-way question
    dlg = dialog_for(ctx, qtbot)
    dialogs.expect("pick_folder", str(root))
    dialogs.expect("choose", answer)
    dlg.browse_action.trigger()
    assert dlg.folder.text() == str(root) and not any(documents(dlg)) and not dlg.steps.touched


def test_only_matching_folders_ask_a_simple_yes_or_no(ctx, qtbot, dialogs, base):
    root = numbered(base / "קיים", "01_ייזום הפרויקט", "02_אפיון ודרישות")
    dlg = dialog_for(ctx, qtbot)
    dialogs.expect("pick_folder", str(root))
    dialogs.expect("ask", True)
    dlg.browse_action.trigger()
    assert "לקשר אותן לשלבים?" in dialogs.texts("ask")[0] and dialogs.texts("choose") == []
    assert documents(dlg)[:2] == [[str(root / "01_ייזום הפרויקט")], [str(root / "02_אפיון ודרישות")]]
    dialogs.expect("pick_folder", str(root))
    dlg.browse_action.trigger()  # the same folder again: everything is linked already, nothing is asked
    assert len(dialogs.texts("ask")) == 1


def test_a_folder_without_numbered_folders_asks_nothing(ctx, qtbot, dialogs, base):
    root = numbered(base / "קיים", "תמונות", "2026", "v2")
    dlg = dialog_for(ctx, qtbot)
    dialogs.expect("pick_folder", str(root))
    dlg.browse_action.trigger()
    assert [name for name, _, _ in dialogs.calls] == ["pick_folder"] and dlg.folder.text() == str(root)
    assert not any(documents(dlg))


def test_an_unreadable_folder_is_still_linked(ctx, qtbot, dialogs, monkeypatch):
    def refuse(_folder):
        raise PermissionError(5, "Access is denied")

    monkeypatch.setattr(folders, "scan", refuse)
    dlg = dialog_for(ctx, qtbot)
    dialogs.expect("pick_folder", r"Z:\אין\כזה")
    dlg.browse_action.trigger()
    assert dlg.folder.text() == r"Z:\אין\כזה" and [name for name, _, _ in dialogs.calls] == ["pick_folder"]


def test_found_folders_are_only_in_the_form_until_it_is_saved(ctx, qtbot, dialogs, base):
    root = numbered(base / "קיים", "02_אפיון")
    dlg = dialog_for(ctx, qtbot)
    dialogs.expect("pick_folder", str(root))
    dialogs.expect("ask", True)
    dlg.browse_action.trigger()
    dialogs.expect("ask", False)  # closing asks: the links are only in the form
    with qtbot.assertNotEmitted(dlg.rejected):
        dlg.reject()
    assert ctx.tasks() == []


# ------------------------------------------------------------------------------------------------ the steps editor


def test_link_adds_a_folder_to_a_step_without_selecting_it(ctx, qtbot):
    dlg = dialog_for(ctx, qtbot)
    editor = dlg.steps
    editor.link(2, [r"D:\פרויקט\03_x"])
    editor.link(2, [r"d:\פרויקט\03_X"])  # the same folder in other letters: once
    assert documents(dlg)[2] == [r"D:\פרויקט\03_x"] and editor.list.currentRow() == -1 and editor.touched


# ------------------------------------------------------------------------------------------------ the preview dialog


def plan_in(base, steps=None, project="פרויקט"):
    library = base / "lib"
    steps = steps if steps is not None else [
        {"title": "04 מפרט ותוכנית עבודה", "kind": "step", "ref": f"{ENG}/04"},
        {"title": "ידני", "kind": "step", "ref": ""},
        {"title": "13 סיכומי דיונים", "kind": "folder", "ref": f"{ENG}/13"},
    ]
    items = folders.plan(str(base / project), steps, PROJECT, str(library))
    return items, folders.look(items)


def test_the_preview_lists_every_folder_with_its_state_and_what_is_added(qtbot, base):
    (base / "פרויקט").mkdir()
    (base / "פרויקט" / "02_ידני").mkdir()
    items, looks = plan_in(base)
    dlg = FoldersDialog(str(base / "פרויקט"), items, looks)
    qtbot.addWidget(dlg)
    table = dlg.table
    assert table.rowCount() == 4
    assert [table.item(row, 0).text() for row in range(4)] == [
        "פרויקט", "04_מפרט ותוכנית עבודה", "02_ידני", "13_סיכומי דיונים"]  # fmt: skip
    assert [table.item(row, 1).text() for row in range(4)] == [
        "קיימת, תקושר", "חדשה", "קיימת, תקושר", "חדשה"]  # fmt: skip
    assert [table.item(row, 2).text() for row in range(4)] == ["אין מה להוסיף", "הסבר", "אין מה להוסיף", "הסבר"]
    assert table.item(1, 2).toolTip() == ltr(folders.README_STAGE)
    assert table.item(3, 2).toolTip() == ltr(folders.README_FOLDER)
    assert dlg.chosen() == frozenset({-1, 0, 1, 2}) and dlg.count_label.text() == "ייווצרו 2 תיקיות חדשות"
    assert not table.item(0, 0).flags() & Qt.ItemFlag.ItemIsUserCheckable  # the project folder is always part of it
    assert table.item(1, 0).flags() & Qt.ItemFlag.ItemIsUserCheckable
    tip = table.item(1, 0).toolTip()
    marks = "\N{LEFT-TO-RIGHT MARK}" + ltr("")  # the mark after every backslash and what wraps the path
    assert "".join(c for c in tip if c not in marks).endswith(r"\פרויקט\04_מפרט ותוכנית עבודה")


def test_the_tooltip_of_the_added_files_wraps_every_name(qtbot, base):
    library = base / "lib" / PROJECT / STAGE_DIRS[3]
    library.mkdir(parents=True)
    (library / "תכולת עבודה (SOW).docx").write_bytes(b"x")
    items, looks = plan_in(base)
    assert looks[1].adds == (folders.README_STAGE, "תכולת עבודה (SOW).docx")
    dlg = FoldersDialog(str(base / "פרויקט"), items, looks)
    qtbot.addWidget(dlg)
    assert dlg.table.item(1, 2).toolTip() == f"{ltr(folders.README_STAGE)}\n{ltr('תכולת עבודה (SOW).docx')}"
    assert dlg.table.item(1, 2).text() == "הסבר + פורמט אחד"


def test_the_preview_says_visibly_that_the_folders_above_the_project_folder_are_made_too(qtbot, base):
    project = base / "קומה א" / "קומה ב" / "פרויקט"  # two levels below a folder that exists
    items = folders.plan(str(project), [{"title": "ידני"}], PROJECT, str(base / "lib"))
    looks = folders.look(items)
    dlg = FoldersDialog(str(project), items, looks)
    qtbot.addWidget(dlg)
    assert looks[0].parents == 2 and dlg.notice.isVisibleTo(dlg)
    assert dlg.notice.text() == "התיקיות שמעל תיקיית המשימה אינן קיימות וייווצרו גם הן (2)"
    assert dlg.count_label.text() == "ייווצרו 4 תיקיות חדשות"  # the project folder, one step folder and the two above
    dlg.table.item(1, 0).setCheckState(Qt.CheckState.Unchecked)
    assert dlg.count_label.text() == "ייווצרו 3 תיקיות חדשות"
    (base / "קומה א" / "קומה ב").mkdir(parents=True)  # the two folders are there now: nothing to tell
    items = folders.plan(str(project), [{"title": "ידני"}], PROJECT, str(base / "lib"))
    plain = FoldersDialog(str(project), items, folders.look(items))
    qtbot.addWidget(plain)
    assert not plain.notice.isVisibleTo(plain) and plain.count_label.text() == "ייווצרו 2 תיקיות חדשות"


def test_a_notice_is_a_visible_line_and_there_is_none_without_one(qtbot, base):
    items, looks = plan_in(base)
    quiet = FoldersDialog(str(base / "פרויקט"), items, looks)
    noisy = FoldersDialog(str(base / "פרויקט"), items, looks, None, "הודעה לדוגמה")
    for dlg in (quiet, noisy):
        qtbot.addWidget(dlg)
    assert not quiet.notice.isVisibleTo(quiet) and quiet.notice.text() == ""
    assert noisy.notice.isVisibleTo(noisy) and noisy.notice.text() == "הודעה לדוגמה" and noisy.notice.wordWrap()


def test_creating_below_missing_folders_makes_them_and_the_real_preview_counts_them(
    ctx, qtbot, dialogs, base, modal
):
    project = base / "קומה א" / "קומה ב" / "מערכת מדידה"
    dlg = dialog_for(ctx, qtbot, type_name="משימה כללית")
    dlg.folder.setText(str(project))
    dlg.make_folders.setChecked(True)
    seen = []

    def look(dialog):  # the REAL preview is open
        seen.append((dialog.notice.text(), dialog.count_label.text()))
        dialog.create_button.click()

    modal(look)
    dlg.save_button.click()
    assert seen == [("התיקיות שמעל תיקיית המשימה אינן קיימות וייווצרו גם הן (2)", "ייווצרו 3 תיקיות חדשות")]
    assert project.is_dir() and ctx.repo.get_task(dlg.saved_ids[0])["folder"] == str(project)


def test_what_is_added_to_a_folder_is_summed_up_short():
    readme, formats = folders.README_STAGE, ("a.docx", "b.docx", "c.docx")
    assert folders_dialog.adds_text(()) == "אין מה להוסיף"
    assert folders_dialog.adds_text((readme,)) == "הסבר"
    assert folders_dialog.adds_text((folders.README_FOLDER, formats[0])) == "הסבר + פורמט אחד"
    assert folders_dialog.adds_text((readme, *formats[:2])) == "הסבר + 2 פורמטים"
    assert folders_dialog.adds_text(formats) == "3 פורמטים"  # the explanation was there already


def test_the_preview_table_is_keyboard_ready_and_never_hides_the_start_of_a_name(qtbot, base):
    items, looks = plan_in(base)
    dlg = FoldersDialog(str(base / "פרויקט"), items, looks)
    qtbot.addWidget(dlg)
    dlg.show()
    qtbot.waitExposed(dlg)
    assert dlg.focusWidget() is dlg.create_button  # Enter creates what is ticked
    dlg.table.setFocus()
    dlg.table.setCurrentCell(1, 0)
    qtbot.keyClick(dlg.table, Qt.Key.Key_Space)  # Space clears the tick of the current folder
    assert 0 not in dlg.chosen() and 1 in dlg.chosen()
    assert "padding: 2px 0px 2px 8px" in dlg.table.styleSheet()  # see the comment where it is set


def test_clearing_a_tick_leaves_that_folder_out_and_the_count_follows(qtbot, base):
    items, looks = plan_in(base)  # the project folder does not exist either: four new folders
    dlg = FoldersDialog(str(base / "פרויקט"), items, looks)
    qtbot.addWidget(dlg)
    assert dlg.count_label.text() == "ייווצרו 4 תיקיות חדשות"
    dlg.table.item(2, 0).setCheckState(Qt.CheckState.Unchecked)
    assert dlg.chosen() == frozenset({-1, 0, 2}) and dlg.count_label.text() == "ייווצרו 3 תיקיות חדשות"
    for row in (1, 3):
        dlg.table.item(row, 0).setCheckState(Qt.CheckState.Unchecked)
    assert dlg.chosen() == frozenset({-1}) and dlg.count_label.text() == "תיווצר תיקייה חדשה אחת"


def test_nothing_new_to_make_says_so(qtbot, base):
    (base / "פרויקט").mkdir()
    items, looks = plan_in(base, steps=[])
    dlg = FoldersDialog(str(base / "פרויקט"), items, looks)
    qtbot.addWidget(dlg)
    assert dlg.count_label.text() == "לא תיווצר תיקייה חדשה" and dlg.create_button.isEnabled()


def test_a_blocked_folder_cannot_be_ticked_and_a_blocked_project_cannot_be_made(qtbot, base):
    (base / "פרויקט").mkdir()
    (base / "פרויקט" / "01_ידני").write_text("x", encoding="utf-8")  # a file in the way of a step folder
    items, looks = plan_in(base, steps=[{"title": "ידני"}])
    dlg = FoldersDialog(str(base / "פרויקט"), items, looks)
    qtbot.addWidget(dlg)
    assert looks[1].state == "file" and dlg.chosen() == frozenset({-1})
    assert not dlg.table.item(1, 0).flags() & Qt.ItemFlag.ItemIsUserCheckable and dlg.create_button.isEnabled()
    (base / "מסמך").write_text("x", encoding="utf-8")
    items, looks = plan_in(base, project="מסמך")
    blocked = FoldersDialog(str(base / "מסמך"), items, looks)
    qtbot.addWidget(blocked)
    assert not blocked.create_button.isEnabled() and "אינה ניתנת ליצירה" in blocked.problem.text()
    assert blocked.chosen() == frozenset() and blocked.skip_button.isEnabled()  # nor can a folder below a file
    assert [blocked.table.item(row, 1).text() for row in range(1, 4)] == ["תיקיית המשימה אינה זמינה"] * 3


@pytest.mark.parametrize("button, mode", [("create_button", "create"), ("skip_button", "skip"), ("back_button", "back")])
def test_the_three_buttons_decide(qtbot, modal, base, button, mode):
    items, looks = plan_in(base)
    modal(lambda dialog: getattr(dialog, button).click())
    answer = folders_dialog.review(None, str(base / "פרויקט"), items, looks)
    assert answer.mode == mode
    assert answer.chosen == (frozenset({-1, 0, 1, 2}) if mode == "create" else frozenset())


def test_the_preview_follows_the_window_rule_and_has_no_stray_latin(qtbot, base, latin_leftovers):
    items, looks = plan_in(base)
    dlg = FoldersDialog(str(base / "פרויקט"), items, looks)
    qtbot.addWidget(dlg)
    assert dlg.windowFlags() & Qt.WindowType.WindowMinMaxButtonsHint
    assert dlg.minimumSizeHint().expandedTo(dlg.minimumSize()) == dlg.minimumSize()
    assert dlg.maximumSize().width() == 16777215 and dlg.layoutDirection() == Qt.LayoutDirection.RightToLeft
    assert latin_leftovers(dlg) == []
    assert dlg.table.accessibleName() == "התיקיות שייווצרו"
