"""Stages and folders from a guide: a new project starts with its stages, "התאמת שלבים" (the picker), the rows in the
steps editor ("?", folded folders, the menu of the right mouse button, removing only after a question), the documents
under the list and the task dialog around them. Message boxes and the picker are patched (see conftest); the real
picker is driven through `modal`."""

from __future__ import annotations

import re
from datetime import date

import pytest
from PySide6.QtCore import QEvent, QPoint, Qt
from PySide6.QtGui import QColor, QContextMenuEvent, QHelpEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMenu, QStyleOptionViewItem, QToolTip, QWidget

from manager_ist import catalog
from manager_ist.ui import stage_picker, steps_editor, widgets
from manager_ist.ui.app import COLORS
from manager_ist.ui.stage_picker import HEADER, KIND, NOTE, REF, StagePicker, explanation
from manager_ist.ui.steps_editor import StepsEditor
from manager_ist.ui.task_dialog import TaskDialog

ENG = catalog.ENGINEERING
PROJECT = "ניהול פרויקט"
STAGES = [f"{n:02}" for n in range(1, 13)]
real_choose = stage_picker.choose  # the autouse `picker` fixture replaces it during every test


def entries(*codes: str) -> list[catalog.Entry]:
    return [catalog.entry(f"{ENG}/{code}") for code in codes]


def rows(editor) -> list[str]:
    """Every row of the list as shown, the folders' group title marked with "#"."""
    items = (editor.list.item(row) for row in range(editor.list.count()))
    return [("# " if item.data(KIND) == HEADER else "") + item.text() for item in items]


def project_dialog(ctx, qtbot, task_id=None) -> TaskDialog:
    ctx.set_today(date(2026, 12, 10))
    dlg = TaskDialog(ctx, task_id)
    qtbot.addWidget(dlg)
    if task_id is None:
        dlg.combos["type_id"].setCurrentIndex(dlg.combos["type_id"].findText(PROJECT))
    return dlg


def editor_with(qtbot, steps: list[dict], key: str = ENG) -> StepsEditor:
    editor = StepsEditor()
    qtbot.addWidget(editor)
    editor.set_catalog(key)
    editor.set_steps(steps)
    return editor


def catalog_step(code: str, **extra) -> dict:
    item = catalog.entry(f"{ENG}/{code}")
    kind = "folder" if item.folder else "step"
    return {"title": catalog.title(item), "kind": kind, "ref": f"{ENG}/{code}", **extra}


def option_of(editor, row: int) -> QStyleOptionViewItem:
    option = QStyleOptionViewItem()
    editor.list.initViewItemOption(option)
    option.rect = editor.list.visualRect(editor.list.model().index(row, 0))
    return option


def hover(editor, row: int, point: QPoint) -> str:
    """The tooltip that hovering `point` of the viewport shows (empty when none)."""
    QToolTip.hideText()
    viewport = editor.list.viewport()
    QApplication.sendEvent(viewport, QHelpEvent(QEvent.Type.ToolTip, point, viewport.mapToGlobal(point)))
    return QToolTip.text() if QToolTip.isVisible() else ""


COPY_DEFAULTS = "העתק שלבי ברירת מחדל של סוג המשימה"


def texts(menu: QMenu) -> list[str]:
    return [action.text() for action in menu.actions() if not action.isSeparator()]


def action(menu: QMenu, text: str):
    return next(a for a in menu.actions() if a.text() == text)


@pytest.fixture
def shown_menus(monkeypatch) -> list[list[str]]:
    """The menus the steps editor opens (their texts); a real menu would wait for a click."""
    shown: list[list[str]] = []

    class Menu(QMenu):
        def exec(self, *_args):
            shown.append(texts(self))

    monkeypatch.setattr(steps_editor, "QMenu", Menu)
    return shown


# ------------------------------------------------------------------------------------------------ the task dialog


def test_a_new_project_starts_with_the_twelve_stages_of_its_guide(ctx, qtbot):
    dlg = TaskDialog(ctx)
    qtbot.addWidget(dlg)
    steps = dlg.steps
    assert not steps.pick_button.isEnabled() and steps.list.count() == 0  # "משימה כללית": no guide, no default steps
    assert not steps.pick_button.isHidden() and "מדריך" in steps.pick_button.toolTip()  # greyed, never gone
    assert steps.hint.text() == "אין שלבים: ההתקדמות נקבעת לפי הסטטוס (0%)" and not steps.hint.isHidden()
    dlg.combos["type_id"].setCurrentIndex(dlg.combos["type_id"].findText(PROJECT))
    assert steps.pick_button.isEnabled() and steps.pick_button.text() == "התאמת שלבים"
    assert rows(steps) == [catalog.title(entry) for entry in entries(*STAGES)]  # no folder
    assert [s["ref"] for s in steps.steps()] == [f"{ENG}/{code}" for code in STAGES]
    assert not any(s["done"] for s in steps.steps()) and steps.hint.isHidden()
    assert steps.progress_label.text() == "\u200f· 0/12" and steps.progress_label.toolTip() == "הושלמו 0 מתוך 12 (0%)"
    assert steps.list.currentRow() == -1 and steps.area.isHidden()  # nothing selected: no documents box yet
    dlg.combos["type_id"].setCurrentIndex(dlg.combos["type_id"].findText("ניהול ניסויים"))  # untouched: follows
    assert len(rows(steps)) == 6 and not steps.refs()
    dlg.combos["type_id"].setCurrentIndex(dlg.combos["type_id"].findText(PROJECT))
    steps.list.item(0).setCheckState(Qt.CheckState.Checked)  # touched: the steps stay with another type
    dlg.combos["type_id"].setCurrentIndex(dlg.combos["type_id"].findText("ניהול ניסויים"))
    assert len(rows(steps)) == 12 and not steps.pick_button.isEnabled()


def test_the_stages_of_a_new_project_are_saved_without_deadlines(ctx, qtbot):
    dlg = project_dialog(ctx, qtbot)
    dlg.title.setText("מערכת מדידה")
    dlg.dates["current_due"].set_date_iso("2027-06-30")  # the task as a whole has a deadline
    dlg.save_button.click()
    task = ctx.repo.get_task(dlg.saved_ids[0])
    assert task["current_due"] == "2027-06-30"
    assert [(s["title"][:2], s["kind"], s["ref"]) for s in task["steps"]] == [
        (code, "step", f"{ENG}/{code}") for code in STAGES
    ]
    assert all(
        set(step) == {"id", "title", "done", "documents", "kind", "ref", "type_step_id", "due_date", "done_date"}
        and step["due_date"] is None and step["done_date"] is None
        for step in task["steps"]
    )
    row = next(r for r in ctx.tasks() if r.id == dlg.saved_ids[0])
    assert (row.steps_done, row.steps_total) == (0, 12)


def test_adjusting_adds_folders_and_takes_out_stages_only_after_a_question(ctx, qtbot, picker, dialogs):
    dlg = project_dialog(ctx, qtbot)
    picker.answer(entries(*(code for code in STAGES if code != "05"), "00", "13"))
    dialogs.expect("ask", True)
    with qtbot.waitSignal(dlg.steps.changed, timeout=1000):
        dlg.steps.pick_button.click()
    assert picker.opened == [(ENG, {f"{ENG}/{code}" for code in STAGES})]
    assert dialogs.texts("ask") == ['להסיר מהמשימה את השלב "05 רכש והתקשרויות"?']
    assert [text[:2] for text in rows(dlg.steps)] == [*(c for c in STAGES if c != "05"), "# ", "00", "13"]
    assert dlg.steps.list.currentItem().text().startswith("00") and not dlg.steps.list.item(13).isHidden()
    assert dlg.steps.progress_label.text() == "\u200f· 0/11"  # the folders are not counted
    picker.answer(entries(*STAGES))  # 05 back, the folders out
    dialogs.expect("ask", True)
    dlg.steps.pick_button.click()
    assert dialogs.texts("ask")[1] == "להסיר מהמשימה את התיקיות האלה?\n• 00 בקרת משימות, לוחות זמנים, תקציב וסיכונים\n• 13 סיכומי דיונים"
    assert rows(dlg.steps) == [catalog.title(entry) for entry in entries(*STAGES)]


def test_saying_no_or_cancelling_the_picker_changes_nothing(qtbot, picker, dialogs):
    editor = editor_with(qtbot, [catalog_step("01"), catalog_step("02", documents=[r"D:\א\ב.docx"])])
    before = editor.steps()
    picker.answer(entries("01"), None)
    dialogs.expect("ask", False)
    with qtbot.assertNotEmitted(editor.changed):
        editor.pick_button.click()  # 02 would go: the question is answered "no"
        editor.pick_button.click()  # cancelled
    assert editor.steps() == before
    assert dialogs.texts("ask") == [
        'להסיר מהמשימה את השלב "02 אפיון ודרישות"?\n\nיוסרו גם הקישורים למסמכים ולתיקיות שצורפו. הקבצים עצמם לא נמחקים.'
    ]


def test_an_adjustment_keeps_steps_typed_by_hand_and_follows_the_order_of_the_guide(qtbot, picker):
    editor = editor_with(qtbot, [catalog_step("01"), {"title": "שלב שלי"}, catalog_step("04"), catalog_step("13")])
    picker.answer(entries("01", "02", "03", "04", "12", "00", "13"))
    editor.pick_button.click()
    assert picker.opened == [(ENG, {f"{ENG}/01", f"{ENG}/04", f"{ENG}/13"})]
    assert [text[:2] for text in rows(editor)] == ["01", "של", "02", "03", "04", "12", "# ", "00", "13"]
    assert editor.list.currentRow() == 2 and editor.touched  # the first one added is selected


def test_save_and_add_another_starts_the_next_project_with_its_stages(ctx, qtbot, dialogs):
    dlg = project_dialog(ctx, qtbot)
    dlg.title.setText("ראשונה")
    dlg.steps.list.setCurrentRow(0)
    dialogs.expect("ask", True)
    dlg.steps.remove()
    dlg.save_more_button.click()
    assert dlg.combos["type_id"].currentText() == PROJECT and dlg.steps.pick_button.isEnabled()
    assert len(rows(dlg.steps)) == 12 and not dlg.steps.touched


def test_a_saved_project_comes_back_with_folded_folders_and_nothing_selected(ctx, qtbot):
    steps = [catalog_step("01", done=True), catalog_step("02"), catalog_step("13", documents=[r"D:\פרויקט\13"])]
    task_id = ctx.repo.save_task({"title": "t", "type_id": next(
        t["id"] for t in ctx.repo.list_items("task_type") if t["name"] == PROJECT)}, [], steps)  # fmt: skip
    dlg = project_dialog(ctx, qtbot, task_id)
    editor = dlg.steps
    assert editor.pick_button.isEnabled()
    assert rows(editor) == ["01 ייזום הפרויקט", "02 אפיון ודרישות", "# תיקיות רוחביות (1)", "13 סיכומי דיונים"]
    assert editor.list.item(3).isHidden() and editor.list.item(2).data(stage_picker.CHEVRON) == "chevron-left"
    assert editor.progress_label.text() == "\u200f· 1/2" and editor.area.isHidden()
    dlg.save_button.click()  # unchanged: saved as it was
    assert [(s["kind"], s["ref"], s["documents"]) for s in ctx.repo.get_task(task_id)["steps"]] == [
        ("step", f"{ENG}/01", []), ("step", f"{ENG}/02", []), ("folder", f"{ENG}/13", [r"D:\פרויקט\13"])]  # fmt: skip


def test_adjusting_the_stages_is_a_change_when_closing(ctx, qtbot, picker, dialogs):
    dlg = project_dialog(ctx, qtbot)
    picker.answer(entries(*STAGES, "13"))
    dlg.steps.pick_button.click()
    dialogs.expect("ask", False)
    with qtbot.assertNotEmitted(dlg.rejected):
        dlg.reject()
    assert dialogs.texts("ask") == ["יש שינויים שלא נשמרו. לסגור את החלון ולוותר עליהם?"]


def test_an_untouched_new_project_closes_without_a_question(ctx, qtbot):
    dlg = project_dialog(ctx, qtbot)
    dlg._initial = dlg._collect()  # what the type filled in is not a change of the user
    with qtbot.waitSignal(dlg.rejected, timeout=1000):
        dlg.reject()


def test_the_form_is_on_the_right_and_the_splitter_between_them_can_be_dragged(ctx, qtbot):
    dlg = project_dialog(ctx, qtbot)
    dlg.resize(1100, 680)
    dlg.show()
    qtbot.waitExposed(dlg)
    form, steps = dlg.splitter.widget(0), dlg.splitter.widget(1)
    assert form.isAncestorOf(dlg.tabs) and steps.isAncestorOf(dlg.steps)
    assert form.mapTo(dlg, QPoint(0, 0)).x() > steps.mapTo(dlg, QPoint(0, 0)).x()  # right to left
    assert not dlg.splitter.childrenCollapsible() and type(dlg.splitter.handle(1)).__name__ == "_Grip"
    before = dlg.splitter.sizes()
    dlg.splitter.setSizes([before[0] - 120, before[1] + 120])  # what dragging the handle does
    assert dlg.splitter.sizes()[1] > before[1] and dlg.steps.width() > 400
    assert form.width() > 400  # the form keeps a usable width
    dlg.hide()


def test_the_project_dialog_fits_the_smallest_window(ctx, qtbot, picker):
    dlg = project_dialog(ctx, qtbot)
    picker.answer(entries(*STAGES, "00", "13", "14", "15", "16"))
    dlg.steps.pick_button.click()
    dlg.steps.list.setCurrentRow(0)
    dlg.resize(dlg.minimumSize())
    dlg.show()
    qtbot.waitExposed(dlg)
    assert dlg.minimumSizeHint().expandedTo(dlg.minimumSize()) == dlg.minimumSize()
    for widget in (dlg.steps.pick_button, dlg.steps.add_button, dlg.steps.add_document_button, dlg.choose_button):
        assert widget.isVisible() and widget.width() > 40, widget
    assert dlg.steps.list.viewport().height() >= 6 * stage_picker.ROW_HEIGHT
    assert dlg.steps.documents.viewport().height() >= 2 * stage_picker.ROW_HEIGHT
    dlg.hide()


def test_no_stray_latin_letters_in_a_project_dialog(ctx, qtbot, latin_leftovers):
    dlg = project_dialog(ctx, qtbot)
    dlg.steps.list.setCurrentRow(3)
    titles = {step["title"] for step in dlg.steps.steps()}  # the updates tab names the steps by their own titles
    leftovers = [text.replace("Ctrl+Enter", "") for text in latin_leftovers(dlg) if text not in titles]
    # (the save shortcut is allowed too)
    assert [text for text in leftovers if re.search("[A-Za-z]", text)] == []  # English only inside the "?"


# ------------------------------------------------------------------------------------------------ the rows


def test_folders_have_no_tick_box_and_are_not_counted(qtbot):
    editor = editor_with(qtbot, [catalog_step("01", done=True), {"title": "ידני"}, catalog_step("00")])
    folder = editor.list.item(3)
    assert folder.data(KIND) == "folder" and not folder.flags() & Qt.ItemFlag.ItemIsUserCheckable
    assert folder.data(Qt.ItemDataRole.CheckStateRole) is None
    assert editor.progress_label.toolTip() == "הושלמו 1 מתוך 2 (50%)"
    assert [s["kind"] for s in editor.steps()] == ["step", "step", "folder"]
    assert editor.list.item(2).flags() == Qt.ItemFlag.ItemIsEnabled  # the group title: not selected or renamed


def test_the_folders_fold_with_a_click_or_the_keyboard(qtbot):
    editor = editor_with(qtbot, [catalog_step("01"), catalog_step("13"), catalog_step("14")])
    header = editor.list.item(1)
    assert [editor.list.item(row).isHidden() for row in (2, 3)] == [True, True]
    assert header.data(NOTE) == "לא נספרות בהתקדמות"
    assert header.data(Qt.ItemDataRole.AccessibleTextRole) == "תיקיות רוחביות (2), לא נספרות בהתקדמות, הקבוצה מקופלת"
    editor.list.itemClicked.emit(header)
    assert [editor.list.item(row).isHidden() for row in (2, 3)] == [False, False]
    assert header.data(stage_picker.CHEVRON) == "chevron-down"
    assert "פתוחה" in header.data(Qt.ItemDataRole.AccessibleTextRole)
    editor.list.setCurrentRow(1)  # the group title, with the keyboard
    QTest.keyClick(editor.list, Qt.Key.Key_Space)
    assert editor.list.item(3).isHidden() and editor.list.currentRow() == 1
    editor.list.itemClicked.emit(header)  # unfolded again
    editor.list.setCurrentRow(3)  # a folder is selected
    assert not editor.area.isHidden()
    editor.list.itemClicked.emit(header)  # folded while its folder is selected: the selection goes to the title
    assert editor.list.currentRow() == 1 and editor.area.isHidden()


def test_the_menu_moves_rows_only_among_their_own_kind_and_removes_after_a_question(qtbot, dialogs):
    editor = editor_with(qtbot, [{"title": "א"}, {"title": "ב"}, catalog_step("13"), catalog_step("14")])
    editor.toggle_folders()
    menu = editor.steps_menu(editor.list.item(1))
    assert texts(menu) == ["שינוי שם", "הזזה למעלה", "הזזה למטה", "הסרת השלב", COPY_DEFAULTS]
    assert not action(menu, COPY_DEFAULTS).isEnabled()  # a type with a guide: the copying is greyed, not gone
    assert action(menu, "הזזה למעלה").isEnabled() and not action(menu, "הזזה למטה").isEnabled()  # not past the title
    menu = editor.steps_menu(editor.list.item(3))
    assert editor.list.currentRow() == 3 and texts(menu)[3] == "הסרת התיקייה"
    assert not action(menu, "הזזה למעלה").isEnabled() and action(menu, "הזזה למטה").isEnabled()
    action(menu, "הזזה למטה").trigger()
    assert [text[:2] for text in rows(editor)] == ["א", "ב", "# ", "14", "13"]
    dialogs.expect("ask", True, True)
    for _ in range(2):
        action(editor.steps_menu(editor.list.item(3)), "הסרת התיקייה").trigger()
    assert rows(editor) == ["א", "ב"]  # the group title went with the last folder
    assert dialogs.texts("ask") == ['להסיר מהמשימה את התיקייה "14 ניהול שינויים וחריגות"?',
                                    'להסיר מהמשימה את התיקייה "13 סיכומי דיונים"?']  # fmt: skip


def test_delete_removes_a_step_only_after_a_question(qtbot, dialogs):
    editor = editor_with(qtbot, [{"title": "הכנה"}, {"title": "ביצוע", "documents": [r"D:\א.docx"]}])
    editor.list.setCurrentRow(1)
    dialogs.expect("ask", False)
    QTest.keyClick(editor.list, Qt.Key.Key_Delete)
    assert rows(editor) == ["הכנה", "ביצוע"] and not editor.touched
    dialogs.expect("ask", True)
    with qtbot.waitSignal(editor.changed, timeout=1000):
        QTest.keyClick(editor.list, Qt.Key.Key_Delete)
    assert rows(editor) == ["הכנה"]
    assert dialogs.texts("ask")[1].startswith('להסיר מהמשימה את השלב "ביצוע"?\n\nיוסרו גם הקישורים')


def test_rename_from_the_menu_opens_the_name_for_typing(qtbot):
    editor = editor_with(qtbot, [catalog_step("04")])
    editor.show()
    qtbot.waitExposed(editor)
    action(editor.steps_menu(editor.list.item(0)), "שינוי שם").trigger()
    assert editor.list.indexWidget(editor.list.currentIndex()) is not None
    editor.hide()


def test_a_type_without_a_guide_offers_its_default_steps_in_the_menu(qtbot):
    editor = editor_with(qtbot, [{"title": "א"}], key="")
    assert texts(editor.steps_menu(editor.list.item(0)))[-1] == COPY_DEFAULTS
    assert texts(editor.steps_menu(None)) == [COPY_DEFAULTS]  # on no row
    assert editor.copy_action.isEnabled() and not editor.pick_button.isEnabled()


def test_with_a_guide_the_copy_of_default_steps_stays_in_the_menu_but_is_greyed(qtbot):
    editor = editor_with(qtbot, [catalog_step("01")])
    copy = action(editor.steps_menu(editor.list.item(0)), COPY_DEFAULTS)
    assert not copy.isEnabled() and editor.pick_button.isEnabled()  # the opposite of a type without a guide


def test_the_right_mouse_button_and_the_menu_key_open_the_menu_of_the_row(qtbot, shown_menus):
    editor = editor_with(qtbot, [catalog_step("01"), catalog_step("02")])
    editor.resize(460, 300)
    editor.show()
    qtbot.waitExposed(editor)
    viewport = editor.list.viewport()
    point = editor.list.visualItemRect(editor.list.item(1)).center()
    QApplication.sendEvent(viewport, QContextMenuEvent(QContextMenuEvent.Reason.Mouse, point, viewport.mapToGlobal(point)))
    assert editor.list.currentRow() == 1 and shown_menus == [["שינוי שם", "הזזה למעלה", "הזזה למטה", "הסרת השלב", COPY_DEFAULTS]]
    editor.list.setCurrentRow(0)
    corner = QPoint(5, 5)
    QApplication.sendEvent(editor.list, QContextMenuEvent(QContextMenuEvent.Reason.Keyboard, corner, editor.list.mapToGlobal(corner)))
    assert len(shown_menus) == 2 and editor.list.currentRow() == 0  # the menu of the selected row
    empty = QPoint(20, viewport.height() - 5)  # below the rows: nothing to offer in a type with a guide
    QApplication.sendEvent(viewport, QContextMenuEvent(QContextMenuEvent.Reason.Mouse, empty, viewport.mapToGlobal(empty)))
    assert len(shown_menus) == 2  # (a greyed copy action alone would be a menu with nothing to offer)
    editor.hide()


def test_a_folder_holds_documents_like_a_step(qtbot, dialogs):
    editor = editor_with(qtbot, [catalog_step("13")])
    editor.toggle_folders()
    editor.list.setCurrentRow(1)
    assert editor.area_title.text() == "מסמכים · 13 סיכומי דיונים"
    dialogs.expect("pick_open_files", [r"D:\פרויקט\13\דיון 1.docx"])
    editor.add_documents_action.trigger()
    assert editor.steps()[0]["documents"] == [r"D:\פרויקט\13\דיון 1.docx"]
    assert editor.list.item(1).toolTip() == "מסמכים ותיקיות בתיקייה: 1"


def test_the_documents_box_is_there_only_while_a_row_is_selected(qtbot):
    editor = editor_with(qtbot, [catalog_step("04"), {"title": "ידני"}])
    editor.resize(460, 500)
    editor.show()
    qtbot.waitExposed(editor)
    assert not editor.area.isVisible() and editor.list.height() > 400  # the list takes the room
    editor.list.setCurrentRow(1)
    assert editor.area.isVisible() and editor.area_title.text() == "מסמכים · ידני"
    assert editor.add_document_button.text() == "מסמך או תיקייה"
    editor.list.item(1).setText("ידני מאוד")
    assert editor.area_title.text() == "מסמכים · ידני מאוד"
    editor.hide()


def test_a_document_link_goes_only_after_a_question_and_its_menu_opens_the_folder(qtbot, dialogs, monkeypatch):
    opened = []
    monkeypatch.setattr(widgets, "open_folder_in_explorer", lambda _parent, path: opened.append(path))
    editor = editor_with(qtbot, [{"title": "ביצוע", "documents": [r"D:\פרויקט\תוצאות.xlsx", r"D:\פרויקט\תמונות"]}])
    editor.list.setCurrentRow(0)
    menu = editor.documents_menu(editor.documents.item(1))
    assert texts(menu) == ["פתיחת התיקייה", "הסרה מהשלב"] and editor.documents.currentRow() == 1
    action(menu, "פתיחת התיקייה").trigger()
    QTest.keyClick(editor.documents, Qt.Key.Key_Return)
    assert opened == [r"D:\פרויקט\תמונות"] * 2
    dialogs.expect("ask", False)
    QTest.keyClick(editor.documents, Qt.Key.Key_Delete)
    assert editor.steps()[0]["documents"] == [r"D:\פרויקט\תוצאות.xlsx", r"D:\פרויקט\תמונות"]
    dialogs.expect("ask", True)
    action(editor.documents_menu(editor.documents.item(0)), "הסרה מהשלב").trigger()
    assert editor.steps()[0]["documents"] == [r"D:\פרויקט\תמונות"]
    assert dialogs.texts("ask") == [f"להסיר את הקישור אל {widgets.ltr(name)}?\nהקובץ או התיקייה עצמם לא נמחקים."
                                    for name in ("תמונות", "תוצאות.xlsx")]  # fmt: skip
    assert editor.documents_menu(None).isEmpty()


def test_the_question_mark_explains_the_entry_with_its_english_name_and_the_row_keeps_its_tooltip(qtbot):
    editor = editor_with(qtbot, [catalog_step("06", documents=[r"D:\a.docx"]), {"title": "ידני"}, catalog_step("13")])
    editor.toggle_folders()
    editor.resize(460, 400)
    editor.show()
    qtbot.waitExposed(editor)
    delegate = editor.list.itemDelegate()
    badge = delegate.badge_rect(option_of(editor, 0), editor.list.model().index(0, 0))
    assert badge.width() == stage_picker.BADGE and badge.right() < editor.list.viewport().width() // 2  # row end: left
    shown = hover(editor, 0, badge.center())
    assert shown == explanation(f"{ENG}/06")
    for part in ("06 תכן ראשוני – PDR", "Preliminary Design Review", "מה מבצעים:", "ICD – מפרט ממשקים",
                 "מתי מתקדמים:", "איפה שומרים מסמכי סקר?"):  # fmt: skip
        assert part in shown
    row = option_of(editor, 0)
    assert hover(editor, 0, row.rect.topRight() + QPoint(-80, 10)) == "מסמכים ותיקיות בשלב: 1"  # on the title
    assert hover(editor, 0, badge.center() + QPoint(-60, 0)) == "מסמכים ותיקיות בשלב: 1"  # beside the "?"
    assert delegate.badge_rect(option_of(editor, 1), editor.list.model().index(1, 0)).isEmpty()  # typed by hand
    folder = delegate.badge_rect(option_of(editor, 3), editor.list.model().index(3, 0))
    shown = hover(editor, 3, folder.center())
    assert "מה שומרים בה:" in shown and "מתי פותחים משימה:" in shown
    editor.hide()


def test_the_advice_of_the_guide_is_in_the_question_mark_of_its_stages():
    assert "מתי פונים לספקים?" in explanation(f"{ENG}/03") and "מתי פונים לספקים?" in explanation(f"{ENG}/05")
    assert "איפה שומרים מסמכי סקר?" in explanation(f"{ENG}/13")
    assert "מתי פונים לספקים" not in explanation(f"{ENG}/01")


def test_a_long_title_is_shortened_to_leave_room_for_the_question_mark(qtbot):
    editor = editor_with(qtbot, [catalog_step("08")])
    delegate, index = editor.list.itemDelegate(), editor.list.model().index(0, 0)
    wide = option_of(editor, 0)
    wide.rect.setWidth(600)
    opt, badge = delegate._parts(wide, index)
    assert opt.text == "08 פיתוח, ייצור ואינטגרציה" and badge.width() == stage_picker.BADGE
    narrow = option_of(editor, 0)
    narrow.rect.setWidth(150)
    opt, badge = delegate._parts(narrow, index)
    assert opt.text.endswith("…") and badge.width() == stage_picker.BADGE  # the "?" stays, never overlapped


def test_the_question_mark_is_drawn_in_the_accent_colour_on_the_selected_row(qtbot):
    editor = editor_with(qtbot, [catalog_step("01"), catalog_step("02")])
    editor.resize(460, 300)
    editor.show()
    qtbot.waitExposed(editor)
    editor.list.setCurrentRow(0)
    image = editor.list.viewport().grab().toImage()
    ratio = image.devicePixelRatio()

    def accent_in(row: int) -> bool:
        badge = editor.list.itemDelegate().badge_rect(option_of(editor, row), editor.list.model().index(row, 0))
        accent = QColor(COLORS["accent"])
        for x in range(badge.left(), badge.right() + 1):
            for y in range(badge.top(), badge.bottom() + 1):
                pixel = image.pixelColor(int(x * ratio), int(y * ratio))
                if max(abs(pixel.red() - accent.red()), abs(pixel.green() - accent.green()),
                       abs(pixel.blue() - accent.blue())) < 40:  # fmt: skip
                    return True
        return False

    assert accent_in(0) and not accent_in(1)
    editor.hide()


def test_a_renamed_stage_keeps_its_explanation(qtbot):
    editor = editor_with(qtbot, [catalog_step("04")])
    editor.list.item(0).setText("04 מפרט ותוכנית עבודה לשלב א")
    assert editor.steps()[0]["ref"] == f"{ENG}/04"
    assert not editor.list.itemDelegate().badge_rect(option_of(editor, 0), editor.list.model().index(0, 0)).isEmpty()


# ------------------------------------------------------------------------------------------------ the picker


def picker_of(qtbot, present=()) -> StagePicker:
    dialog = StagePicker(ENG, set(present))
    qtbot.addWidget(dialog)
    return dialog


def ticked(dialog) -> list[str]:
    items = (dialog.list.item(row) for row in range(dialog.list.count()))
    return [item.data(REF)[-2:] for item in items if item.data(KIND) != HEADER and item.checkState() == Qt.CheckState.Checked]


def test_a_task_with_nothing_from_the_guide_starts_with_every_stage_and_no_folder(qtbot):
    dialog = picker_of(qtbot)
    assert ticked(dialog) == STAGES
    assert dialog.count_label.text() == "במשימה: שלבים 12, תיקיות 0" and dialog.ok_button.text() == "אישור"
    assert dialog.stage_header.data(NOTE) == "12 מתוך 12 נבחרו"
    assert dialog.folder_header.data(NOTE) == "0 מתוך 5 נבחרו · לא נספרות בהתקדמות"
    assert dialog.list.currentRow() == 1 and [c.code for c in dialog.chosen()] == STAGES


def test_quick_choices_leave_out_stages_and_keep_the_folders(qtbot):
    dialog = picker_of(qtbot)
    labels = [button.text() for button in dialog.preset_buttons]
    assert labels == ["פרויקט מלא", "בלי רכש", "רכישת מוצר מדף"]
    assert all("ברכישת מוצר מדף" in button.toolTip() for button in dialog.preset_buttons)  # the guide's advice
    dialog.list.item(dialog.list.count() - 1).setCheckState(Qt.CheckState.Checked)  # folder 16
    dialog.preset_buttons[2].click()
    assert ticked(dialog) == ["01", "02", "03", "04", "05", "08", "09", "10", "11", "12", "16"]
    dialog.preset_buttons[1].click()
    assert "05" not in ticked(dialog) and {"06", "07", "16"} <= set(ticked(dialog))
    dialog.preset_buttons[0].click()
    assert len(ticked(dialog)) == 13
    assert dialog.count_label.text() == "במשימה: שלבים 12, תיקיות 1"


def test_what_the_task_has_is_ticked_and_can_be_unticked_and_nothing_else_is_suggested(qtbot):
    dialog = picker_of(qtbot, {f"{ENG}/01", f"{ENG}/13"})
    first = dialog.list.item(1)
    assert first.checkState() == Qt.CheckState.Checked and first.flags() & Qt.ItemFlag.ItemIsUserCheckable
    assert ticked(dialog) == ["01", "13"] and [e.code for e in dialog.chosen()] == ["01", "13"]
    first.setCheckState(Qt.CheckState.Unchecked)
    assert [e.code for e in dialog.chosen()] == ["13"] and dialog.count_label.text() == "במשימה: שלבים 0, תיקיות 1"


def test_the_picker_is_hebrew_right_to_left_and_fits_its_smallest_size(qtbot, latin_leftovers):
    dialog = picker_of(qtbot)
    assert dialog.layoutDirection() == Qt.LayoutDirection.RightToLeft
    assert latin_leftovers(dialog) == []
    assert dialog.windowTitle() == "התאמת שלבים"
    dialog.resize(dialog.minimumSize())
    dialog.show()
    qtbot.waitExposed(dialog)
    assert dialog.minimumSizeHint().expandedTo(dialog.minimumSize()) == dialog.minimumSize()
    assert dialog.list.viewport().height() >= 8 * stage_picker.ROW_HEIGHT
    dialog.hide()


@pytest.mark.parametrize("accept", [True, False])
def test_choose_returns_what_the_task_is_to_have_or_none_when_cancelled(qtbot, modal, accept):
    parent = QWidget()
    qtbot.addWidget(parent)

    def answer(dialog) -> None:
        dialog.preset_buttons[1].click()  # no procurement
        if accept:
            dialog.ok_button.click()
        else:
            dialog.reject()

    modal(answer)
    chosen = real_choose(parent, ENG, {f"{ENG}/01"})
    assert ([e.code for e in chosen] if accept else chosen) == ([c for c in STAGES if c != "05"] if accept else None)
