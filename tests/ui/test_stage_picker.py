"""Stages and folders from a catalog: the picker, their rows in the steps editor (English name, "?", folded
folders), the card under the list and the task dialog around them. Message boxes and the picker itself are
patched (see conftest); the real picker is driven through `modal`."""

from __future__ import annotations

import re
from datetime import date

import pytest
from PySide6.QtCore import QEvent, QPoint, Qt
from PySide6.QtGui import QColor, QHelpEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QStyleOptionViewItem, QToolTip, QWidget

from manager_ist import catalog
from manager_ist.ui import stage_picker
from manager_ist.ui.app import COLORS
from manager_ist.ui.stage_picker import HEADER, KIND, NOTE, REF, StagePicker, explanation
from manager_ist.ui.steps_editor import StepsEditor
from manager_ist.ui.task_dialog import TaskDialog

ENG = catalog.ENGINEERING
PROJECT = "פרויקט הנדסי"
real_choose = stage_picker.choose  # the autouse `picker` fixture replaces it during every test


def entries(*codes: str) -> list[catalog.Entry]:
    return [catalog.entry(f"{ENG}/{code}") for code in codes]


def rows(editor) -> list[str]:
    """Every row of the list as shown, the folders' group title marked with "#"."""
    items = (editor.list.item(row) for row in range(editor.list.count()))
    return [("# " if item.data(KIND) == HEADER else "") + item.text() for item in items]


def row_of(editor, text: str) -> int:
    return next(row for row in range(editor.list.count()) if editor.list.item(row).text() == text)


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


# ------------------------------------------------------------------------------------------------ the task dialog


def test_the_project_type_offers_the_picker_instead_of_the_default_steps(ctx, qtbot):
    dlg = TaskDialog(ctx)
    qtbot.addWidget(dlg)
    steps = dlg.steps
    assert steps.pick_button.isHidden() and not dlg.copy_steps.isHidden() and not dlg.copy_button.isHidden()
    dlg.combos["type_id"].setCurrentIndex(dlg.combos["type_id"].findText(PROJECT))
    assert not steps.pick_button.isHidden() and dlg.copy_steps.isHidden() and dlg.copy_button.isHidden()
    assert steps.hint.text() == "אפשר לבחור שלבים ותיקיות מהמדריך של סוג המשימה, או להוסיף שלב"
    assert steps.list.count() == 0  # nothing is added before the user chooses
    dlg.combos["type_id"].setCurrentIndex(dlg.combos["type_id"].findText("משימה כללית"))
    assert steps.pick_button.isHidden() and not dlg.copy_steps.isHidden() and not dlg.copy_button.isHidden()


def test_chosen_stages_and_folders_become_steps_without_deadlines_and_are_saved(ctx, qtbot, picker):
    dlg = project_dialog(ctx, qtbot)
    dlg.title.setText("מערכת מדידה")
    dlg.dates["current_due"].set_date_iso("2027-06-30")  # the task as a whole has a deadline
    picker.answer(entries("01", "02", "04", "00", "13"))
    with qtbot.waitSignal(dlg.steps.changed, timeout=1000):
        dlg.steps.pick_button.click()
    assert picker.opened == [(ENG, set())]
    assert rows(dlg.steps) == [
        "01 ייזום הפרויקט", "02 אפיון ודרישות", "04 מפרט ותוכנית עבודה",
        "# תיקיות רוחביות (2)", "00 בקרת משימות, לוחות זמנים, תקציב וסיכונים", "13 סיכומי דיונים",
    ]  # fmt: skip
    assert not dlg.steps.list.item(4).isHidden()  # the folders just chosen are shown
    assert dlg.steps.list.currentRow() == 0 and dlg.steps.progress_label.text() == "הושלמו 0 מתוך 3 (0%)"
    dlg.save_button.click()
    task = ctx.repo.get_task(dlg.saved_ids[0])
    assert task["current_due"] == "2027-06-30"
    assert [(s["title"][:2], s["kind"], s["ref"]) for s in task["steps"]] == [
        ("01", "step", f"{ENG}/01"), ("02", "step", f"{ENG}/02"), ("04", "step", f"{ENG}/04"),
        ("00", "folder", f"{ENG}/00"), ("13", "folder", f"{ENG}/13"),
    ]  # fmt: skip
    assert all(set(step) == {"id", "title", "done", "documents", "kind", "ref"} for step in task["steps"])  # no dates
    row = next(r for r in ctx.tasks() if r.id == dlg.saved_ids[0])
    assert (row.steps_done, row.steps_total) == (0, 3)  # the folders are not counted


def test_a_second_choice_sees_what_is_there_and_goes_in_the_order_of_the_guide(ctx, qtbot, picker):
    editor = editor_with(qtbot, [catalog_step("01"), {"title": "שלב שלי"}, catalog_step("04"), catalog_step("13")])
    picker.answer(entries("02", "03", "12", "00"))
    editor.pick_button.click()
    assert picker.opened == [(ENG, {f"{ENG}/01", f"{ENG}/04", f"{ENG}/13"})]
    assert [text[:2] for text in rows(editor)] == ["01", "של", "02", "03", "04", "12", "# ", "00", "13"]
    assert editor.list.currentRow() == 2 and editor.touched  # the first one added is selected
    picker.answer([])  # cancelled: nothing changes
    with qtbot.assertNotEmitted(editor.changed):
        editor.pick_button.click()
    assert len(rows(editor)) == 9


def test_save_and_add_another_keeps_the_project_type_and_starts_empty(ctx, qtbot, picker):
    dlg = project_dialog(ctx, qtbot)
    dlg.title.setText("ראשונה")
    picker.answer(entries("01"))
    dlg.steps.pick_button.click()
    dlg.save_more_button.click()
    assert dlg.combos["type_id"].currentText() == PROJECT and not dlg.steps.pick_button.isHidden()
    assert dlg.steps.list.count() == 0 and dlg.copy_steps.isHidden()


def test_a_saved_project_comes_back_with_folded_folders_and_its_explanations(ctx, qtbot, dialogs):
    steps = [catalog_step("01", done=True), catalog_step("02"), catalog_step("13", documents=[r"D:\פרויקט\13"])]
    task_id = ctx.repo.save_task({"title": "t", "type_id": next(
        t["id"] for t in ctx.repo.list_items("task_type") if t["name"] == PROJECT)}, [], steps)  # fmt: skip
    dlg = project_dialog(ctx, qtbot, task_id)
    editor = dlg.steps
    assert not editor.pick_button.isHidden() and dlg.copy_button.isHidden()
    assert rows(editor) == ["01 ייזום הפרויקט", "02 אפיון ודרישות", "# תיקיות רוחביות (1)", "13 סיכומי דיונים"]
    assert editor.list.item(3).isHidden() and editor.list.item(2).data(stage_picker.CHEVRON) == "chevron-left"
    assert editor.progress_label.text() == "הושלמו 1 מתוך 2 (50%)"
    dlg.save_button.click()  # unchanged: saved as it was
    assert [(s["kind"], s["ref"], s["documents"]) for s in ctx.repo.get_task(task_id)["steps"]] == [
        ("step", f"{ENG}/01", []), ("step", f"{ENG}/02", []), ("folder", f"{ENG}/13", [r"D:\פרויקט\13"])]  # fmt: skip


def test_choosing_stages_is_a_change_when_closing(ctx, qtbot, picker, dialogs):
    dlg = project_dialog(ctx, qtbot)
    picker.answer(entries("01"))
    dlg.steps.pick_button.click()
    dialogs.expect("ask", False)
    with qtbot.assertNotEmitted(dlg.rejected):
        dlg.reject()
    assert dialogs.texts("ask") == ["יש שינויים שלא נשמרו. לסגור את החלון ולוותר עליהם?"]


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
    picker.answer(entries(*(f"{n:02}" for n in range(1, 13)), "00", "13", "14", "15", "16"))
    dlg.steps.pick_button.click()
    dlg.resize(dlg.minimumSize())
    dlg.show()
    qtbot.waitExposed(dlg)
    assert dlg.minimumSizeHint().expandedTo(dlg.minimumSize()) == dlg.minimumSize()
    for widget in (dlg.steps.pick_button, dlg.steps.add_button, dlg.steps.card_title, dlg.steps.about):
        assert widget.isVisible() and widget.width() > 40, widget
    assert dlg.steps.list.viewport().height() >= 4 * stage_picker.ROW_HEIGHT
    dlg.hide()


def test_no_stray_latin_letters_in_a_project_dialog(ctx, qtbot, picker, latin_leftovers):
    dlg = project_dialog(ctx, qtbot)
    picker.answer(entries("04", "13"))
    dlg.steps.pick_button.click()
    leftovers = [text.replace("Ctrl+Enter", "") for text in latin_leftovers(dlg)]  # the save shortcut is allowed
    assert [text for text in leftovers if re.search("[A-Za-z]", text)] == []  # English names are shown isolated


# ------------------------------------------------------------------------------------------------ the rows


def test_folders_have_no_tick_box_and_are_not_counted(qtbot):
    editor = editor_with(qtbot, [catalog_step("01", done=True), {"title": "ידני"}, catalog_step("00")])
    folder = editor.list.item(3)
    assert folder.data(KIND) == "folder" and not folder.flags() & Qt.ItemFlag.ItemIsUserCheckable
    assert folder.data(Qt.ItemDataRole.CheckStateRole) is None
    assert editor.progress_label.text() == "הושלמו 1 מתוך 2 (50%)"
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
    editor.list.itemClicked.emit(header)  # folded while its folder is selected: the selection goes to the title
    assert editor.list.currentRow() == 1 and editor.card_tabs.isHidden() and editor.hint.isVisibleTo(editor)


def test_rows_move_only_among_their_own_kind_and_the_title_goes_with_the_last_folder(qtbot):
    editor = editor_with(qtbot, [{"title": "א"}, {"title": "ב"}, catalog_step("13"), catalog_step("14")])
    editor.toggle_folders()
    editor.list.setCurrentRow(1)
    assert editor.up_button.isEnabled() and not editor.down_button.isEnabled()  # "ב" cannot pass the title
    editor.list.setCurrentRow(3)
    assert not editor.up_button.isEnabled() and editor.down_button.isEnabled()
    editor.down_button.click()
    assert [text[:2] for text in rows(editor)] == ["א", "ב", "# ", "14", "13"]
    for _ in range(2):
        editor.list.setCurrentRow(3)
        editor.remove_button.click()
    assert rows(editor) == ["א", "ב"]


def test_a_folder_holds_documents_like_a_step(qtbot, dialogs):
    editor = editor_with(qtbot, [catalog_step("13")])
    editor.toggle_folders()
    editor.list.setCurrentRow(1)
    dialogs.expect("pick_open_files", [r"D:\פרויקט\13\דיון 1.docx"])
    editor.add_documents_action.trigger()
    assert editor.steps()[0]["documents"] == [r"D:\פרויקט\13\דיון 1.docx"]
    assert editor.list.item(1).toolTip() == "מסמכים ותיקיות בתיקייה: 1"


def test_the_question_mark_explains_the_entry_and_the_rest_of_the_row_keeps_its_tooltip(qtbot):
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
                 "מתי מתקדמים:"):  # fmt: skip
        assert part in shown
    row = option_of(editor, 0)
    title = row.rect.topRight() + QPoint(-80, 10)  # on the title, at the start of the row
    assert hover(editor, 0, title) == "מסמכים ותיקיות בשלב: 1"
    assert delegate.badge_rect(option_of(editor, 1), editor.list.model().index(1, 0)).isEmpty()  # typed by hand
    folder = delegate.badge_rect(option_of(editor, 3), editor.list.model().index(3, 0))
    shown = hover(editor, 3, folder.center())
    assert "מה שומרים בה:" in shown and "מתי פותחים משימה:" in shown
    editor.hide()


def test_the_english_name_gives_way_to_the_title_when_the_list_is_narrow(qtbot):
    editor = editor_with(qtbot, [catalog_step("08")])
    delegate, index = editor.list.itemDelegate(), editor.list.model().index(0, 0)
    item = catalog.entry(f"{ENG}/08")
    wide = option_of(editor, 0)
    wide.rect.setWidth(600)
    _opt, english, badge = delegate._parts(wide, index, item)
    assert english.width() > 100 and _opt.text == "08 פיתוח, ייצור ואינטגרציה"
    narrow = option_of(editor, 0)
    narrow.rect.setWidth(220)
    _opt, english, badge = delegate._parts(narrow, index, item)
    assert english.width() == 0 and badge.width() == stage_picker.BADGE  # the "?" stays
    assert _opt.text != item.name and _opt.text.endswith("…")  # the title is shortened, never overlapped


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


# ------------------------------------------------------------------------------------------------ the card


def test_the_card_shows_what_the_guide_asks_for_and_remembers_the_documents_tab(qtbot):
    editor = editor_with(qtbot, [catalog_step("04"), {"title": "ידני"}, catalog_step("09"), catalog_step("13")])
    tabs = editor.card_tabs
    assert editor.card_title.text() == "04 מפרט ותוכנית עבודה" and "Specification & Plan" in editor.card_english.text()
    assert tabs.isTabVisible(0) and tabs.currentIndex() == 0 and tabs.tabText(0) == "מה נדרש בשלב"
    page = editor.about.toPlainText()
    for part in ("מסמכים ותוצרים", "SOW", "תכולת עבודה", "מה יימסר, מי יבצע ומתי", "מתי מתקדמים"):
        assert part in page
    assert "מה מבצעים" not in page and "מתי פונים לספקים" not in page  # the short page: the rest is in the "?"
    editor.list.setCurrentRow(1)  # typed by hand: only its documents
    assert not tabs.isTabVisible(0) and tabs.currentIndex() == 1 and editor.card_english.text() == ""
    editor.list.setCurrentRow(2)
    assert tabs.currentIndex() == 0
    tabs.tabBarClicked.emit(1)  # the user looks at the documents
    tabs.setCurrentIndex(1)
    editor.list.setCurrentRow(0)
    assert tabs.currentIndex() == 1  # and keeps looking at them from stage to stage
    editor.toggle_folders()
    editor.list.setCurrentRow(4)
    assert tabs.tabText(0) == "מה שומרים בה" and "מתי פותחים משימה" in editor.about.toPlainText()


def test_a_renamed_stage_keeps_its_explanation(qtbot):
    editor = editor_with(qtbot, [catalog_step("04")])
    editor.list.item(0).setText("04 מפרט ותוכנית עבודה לשלב א")
    assert editor.steps()[0]["ref"] == f"{ENG}/04" and editor.card_title.text() == "04 מפרט ותוכנית עבודה לשלב א"
    assert "SOW" in editor.about.toPlainText()


# ------------------------------------------------------------------------------------------------ the picker


def picker_of(qtbot, present=()) -> StagePicker:
    dialog = StagePicker(ENG, set(present))
    qtbot.addWidget(dialog)
    return dialog


def ticked(dialog) -> list[str]:
    items = (dialog.list.item(row) for row in range(dialog.list.count()))
    return [item.data(REF)[-2:] for item in items if item.data(KIND) != HEADER and item.checkState() == Qt.CheckState.Checked]


def test_a_new_choice_starts_with_every_stage_and_no_folder(qtbot):
    dialog = picker_of(qtbot)
    assert ticked(dialog) == [f"{n:02}" for n in range(1, 13)]
    assert dialog.count_label.text() == "נבחרו להוספה: שלבים 12, תיקיות 0" and dialog.add_button.isEnabled()
    assert dialog.stage_header.data(NOTE) == "12 מתוך 12 נבחרו"
    assert dialog.folder_header.data(NOTE) == "0 מתוך 5 נבחרו · לא נספרות בהתקדמות"
    assert dialog.list.currentRow() == 1 and "01 ייזום הפרויקט" in dialog.details.toPlainText()
    assert [c.code for c in dialog.chosen()] == [f"{n:02}" for n in range(1, 13)]


def test_quick_choices_leave_out_stages_and_keep_the_folders(qtbot):
    dialog = picker_of(qtbot)
    labels = [button.text() for button in dialog.preset_buttons]
    assert labels == ["פרויקט מלא", "בלי רכש", "רכישת מוצר מדף"]
    dialog.list.item(dialog.list.count() - 1).setCheckState(Qt.CheckState.Checked)  # folder 16
    dialog.preset_buttons[2].click()
    assert ticked(dialog) == ["01", "02", "03", "04", "05", "08", "09", "10", "11", "12", "16"]
    dialog.preset_buttons[1].click()
    assert "05" not in ticked(dialog) and {"06", "07", "16"} <= set(ticked(dialog))
    dialog.preset_buttons[0].click()
    assert len(ticked(dialog)) == 13
    assert dialog.count_label.text() == "נבחרו להוספה: שלבים 12, תיקיות 1"


def test_what_the_task_has_is_ticked_and_locked_and_nothing_else_is_suggested(qtbot):
    dialog = picker_of(qtbot, {f"{ENG}/01", f"{ENG}/13"})
    first = dialog.list.item(1)
    assert first.checkState() == Qt.CheckState.Checked and not first.flags() & Qt.ItemFlag.ItemIsUserCheckable
    assert first.toolTip() == "כבר במשימה"
    assert ticked(dialog) == ["01", "13"] and dialog.chosen() == []
    assert not dialog.add_button.isEnabled() and dialog.count_label.text() == "נבחרו להוספה: שלבים 0, תיקיות 0"
    dialog.clear_all_button.click()
    assert ticked(dialog) == ["01", "13"]  # the locked ones stay
    dialog.select_all_button.click()
    assert len(ticked(dialog)) == 17 and len(dialog.chosen()) == 15 and dialog.add_button.isEnabled()
    assert [e.code for e in dialog.chosen()][-4:] == ["00", "14", "15", "16"]  # in the order of the guide


def test_the_details_show_the_advice_that_belongs_to_the_entry(qtbot):
    dialog = picker_of(qtbot)
    dialog.list.setCurrentRow(3)  # 03
    page = dialog.details.toPlainText()
    for part in ("03 סקר שוק ובדיקת היתכנות", "Market & Feasibility", "מה מבצעים", "RFI", "מתי פונים לספקים?"):
        assert part in page
    dialog.list.setCurrentRow(1)
    assert "מתי פונים לספקים?" not in dialog.details.toPlainText()
    dialog.list.setCurrentRow(0)  # a group title: nothing to explain
    assert dialog.details.toPlainText() == ""
    assert "בחירת השלבים" in dialog.guide_button.toolTip() and dialog.guide_button.accessibleName() == "הערות המדריך"


def test_the_picker_is_hebrew_and_right_to_left(qtbot, latin_leftovers):
    dialog = picker_of(qtbot)
    assert dialog.layoutDirection() == Qt.LayoutDirection.RightToLeft
    assert latin_leftovers(dialog) == []
    assert dialog.windowTitle() == "בחירת שלבים ותיקיות"


@pytest.mark.parametrize("accept", [True, False])
def test_choose_returns_the_new_choice_or_nothing_when_cancelled(qtbot, modal, accept):
    parent = QWidget()
    qtbot.addWidget(parent)

    def answer(dialog) -> None:
        dialog.preset_buttons[1].click()  # no procurement
        if accept:
            dialog.add_button.click()
        else:
            dialog.reject()

    modal(answer)
    chosen = real_choose(parent, ENG, {f"{ENG}/01"})
    assert [e.code for e in chosen] == (["02", "03", "04", *(f"{n:02}" for n in range(6, 13))] if accept else [])
