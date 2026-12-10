"""Work type dialog, field dialog (with its options editor) and the fields table, driven like a user on real sessions.

Every modal box (confirmations, error boxes, the dialogs' ``exec``) is replaced by a scripted answer, so nothing can
hang on a real modal window. The database is checked through the services after each action.
"""

from __future__ import annotations

import random
import re
import time
from pathlib import Path

import pytest
from helpers_ui_worktypes import DEMO_TYPE_NAME, ensure_demo_type, ensure_type, overlapping_children, type_text
from helpers_worktypes import (
    audit_count,
    audit_rows,
    changes_of,
    make_category,
    make_choice_field,
    make_field,
    make_person,
    make_task,
    make_type,
    unique,
)
from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, Qt
from PySide6.QtGui import QGuiApplication, QKeyEvent, QKeySequence, QMouseEvent, QShortcut
from PySide6.QtWidgets import QApplication, QDialog, QHeaderView, QLabel, QScrollArea, QToolButton

from researchmanager.core import people as people_service
from researchmanager.core import worktypes as wt
from researchmanager.core.constants import FIELD_TYPES, PROGRESS_MODES
from researchmanager.errors import ReadOnlyWorkspace, ValidationError
from researchmanager.i18n import has_key, ltr, t
from researchmanager.ui import dialogs, theme
from researchmanager.database.connection import tx
from researchmanager.ui.editors import dialog_layout
from researchmanager.ui.editors.field_choices import ChoicesEditor, DraftChoice, apply_choice_changes
from researchmanager.ui.editors.field_dialog import FieldDialog
from researchmanager.ui.editors.worktype_dialog import (
    TypeNameDialog,
    WorkTypeDialog,
    duplicate_type_flow,
    edit_type_flow,
    progress_mode_hint,
    progress_mode_label,
)
from researchmanager.ui.widgets.fields_table import FieldsEditor
from researchmanager.ui.widgets.metadata_inputs import SCROLLBAR_GAP, NumberInput, scrollbar_margins
from researchmanager.ui.widgets.pickers import NullableDateEdit
from researchmanager.ui.widgets.swatches import PALETTE

ROOT = Path(__file__).resolve().parent.parent


# ================================================================================================ scaffolding


class Script:
    """Scripted modal answers and a record of everything that was shown."""

    def __init__(self, monkeypatch) -> None:
        self.confirms: list[bool] = []
        self.confirm_calls: list[tuple[str, dict]] = []
        self.errors: list[str] = []
        self.action = None  # called with the dialog instead of ``exec``
        self.opened: list[QDialog] = []
        monkeypatch.setattr(dialogs, "confirm", self._confirm)
        monkeypatch.setattr(dialogs, "info", lambda parent, text, **kw: pytest.fail(f"unexpected info: {text}"))
        monkeypatch.setattr(dialogs, "warn", lambda parent, text, **kw: pytest.fail(f"unexpected warn: {text}"))
        monkeypatch.setattr(dialogs, "choose", lambda *a, **k: pytest.fail("unexpected choose"))
        monkeypatch.setattr(dialogs, "show_error", self._error)
        for cls in (WorkTypeDialog, TypeNameDialog, FieldDialog):
            monkeypatch.setattr(cls, "exec", lambda dialog: self._exec(dialog))

    def _confirm(self, parent, text, **kwargs) -> bool:
        self.confirm_calls.append((text, kwargs))
        return self.confirms.pop(0) if self.confirms else False

    def _error(self, parent, error, **kwargs) -> None:
        self.errors.append(error.user_message() if hasattr(error, "user_message") else str(error))

    def _exec(self, dialog: QDialog) -> int:
        self.opened.append(dialog)
        if self.action is None:
            pytest.fail("a dialog was opened but no action was scripted")
        self.action(dialog)
        return int(dialog.result())


@pytest.fixture(autouse=True)
def script(monkeypatch) -> Script:
    return Script(monkeypatch)


def show(qtbot, dialog):
    qtbot.addWidget(dialog)
    return dialog


def press(widget, key: Qt.Key, modifiers=Qt.KeyboardModifier.NoModifier) -> None:
    """Deliver a key press + release straight to ``widget`` (no shortcut matching, like a focused widget)."""
    for kind in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
        QApplication.sendEvent(widget, QKeyEvent(kind, key, modifiers))


def double_click(viewport, point: QPoint) -> None:
    """A real double click on a view's viewport (``QTest.mouseDClick`` does not produce the double-click event)."""
    local = QPointF(point)
    for kind in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonRelease, QEvent.Type.MouseButtonDblClick):
        pressed = Qt.MouseButton.NoButton if kind == QEvent.Type.MouseButtonRelease else Qt.MouseButton.LeftButton
        QApplication.sendEvent(
            viewport,
            QMouseEvent(kind, local, viewport.mapToGlobal(local), Qt.MouseButton.LeftButton, pressed,
                        Qt.KeyboardModifier.NoModifier),  # fmt: skip
        )


def fire_shortcut(widget, sequence: str) -> None:
    """Fire the widget's own ``QShortcut`` for ``sequence`` ("Alt+Up", "Delete").

    The offscreen platform never activates a window, so Qt does not route key events to shortcuts there: the shortcut
    objects are activated directly (their key and their widget-only context are asserted, so the wiring is covered).
    """
    matches = [s for s in widget.findChildren(QShortcut) if s.key() == QKeySequence(sequence)]
    assert len(matches) == 1, f"no single shortcut {sequence} on {widget}"
    assert matches[0].context() == Qt.ShortcutContext.WidgetShortcut
    matches[0].activated.emit()


def reload_type(session, type_id: int):
    return wt.get_work_type(session.conn, type_id)


def live_labels(session, type_id: int) -> list[str]:
    return [spec.label for spec in wt.describe_fields(session.conn, type_id)]


def inline_error(dialog) -> str:
    """The text of the dialog's inline error line ('' while it is hidden)."""
    return dialog.error_label.text() if dialog.error_label.isVisibleTo(dialog) else ""


def message_of(code: str, **params) -> str:
    return ValidationError(code, **params).user_message()


# ================================================================================================ work type dialog


def test_new_type_dialog_starts_with_tasks_only_and_safe_defaults(session, qtbot, rtl_app):
    dialog = show(qtbot, WorkTypeDialog(session))
    assert dialog.windowTitle() == t("wtdlg.title_new") and not dialog.read_only
    assert {c: box.isChecked() for c, box in dialog.applies_boxes.items()} == {
        "applies_task": True, "applies_project": False, "applies_subproject": False,
    }  # fmt: skip
    assert dialog.mode_combo.value() == "auto"
    assert dialog.category_combo.value() is None and dialog.color_picker.value() is None
    assert dialog.icon_picker.value() is None
    assert not dialog.is_dirty() and inline_error(dialog) == ""


def test_create_a_type_with_every_attribute(session, qtbot, rtl_app):
    category = make_category(session, "קטגוריה לסוג")
    dialog = show(qtbot, WorkTypeDialog(session))
    dialog.name_edit.setText("  ניסוי מחקר חדש  ")
    dialog.description_edit.setPlainText("תיאור הסוג")
    dialog.applies_boxes["applies_project"].setChecked(True)
    dialog.applies_boxes["applies_subproject"].setChecked(True)
    assert dialog.category_combo.set_value(category)
    assert dialog.mode_combo.set_value("weighted_steps")
    dialog.color_picker.set_value("#175cd3")
    dialog.icon_picker.set_value("flask")
    assert dialog.is_dirty()
    dialog.accept()
    assert dialog.result() == QDialog.DialogCode.Accepted and dialog.saved_id is not None
    row = reload_type(session, dialog.saved_id)
    assert row["name"] == "ניסוי מחקר חדש" and row["description"] == "תיאור הסוג"
    assert (row["applies_task"], row["applies_project"], row["applies_subproject"]) == (1, 1, 1)
    assert row["default_category_id"] == category and row["default_progress_mode"] == "weighted_steps"
    assert row["color"] == "#175cd3" and row["icon"] == "flask"


def test_create_a_minimal_type_and_clear_optional_values(session, qtbot, rtl_app):
    dialog = show(qtbot, WorkTypeDialog(session))
    name = unique("סוג מינימלי")
    dialog.name_edit.setText(name)
    dialog.accept()
    row = reload_type(session, dialog.saved_id)
    assert row["name"] == name and row["description"] is None and row["color"] is None and row["icon"] is None
    assert row["default_category_id"] is None and row["default_progress_mode"] == "auto"
    assert (row["applies_task"], row["applies_project"], row["applies_subproject"]) == (1, 0, 0)


@pytest.mark.parametrize("name", ["", "   ", "\t\n"])
def test_a_blank_name_is_refused_inline_and_nothing_is_created(session, qtbot, rtl_app, name):
    before = len(wt.list_work_types(session.conn, include_archived=True))
    dialog = show(qtbot, WorkTypeDialog(session))
    dialog.name_edit.setText(name)
    dialog.accept()
    assert dialog.result() != QDialog.DialogCode.Accepted and dialog.saved_id is None
    assert inline_error(dialog) == t("error.required")
    assert len(wt.list_work_types(session.conn, include_archived=True)) == before


def test_no_item_kind_ticked_shows_the_service_message_inline(session, qtbot, rtl_app):
    dialog = show(qtbot, WorkTypeDialog(session))
    dialog.name_edit.setText(unique())
    dialog.applies_boxes["applies_task"].setChecked(False)
    dialog.accept()
    assert dialog.saved_id is None and inline_error(dialog) == message_of("worktype_applies_none")
    dialog.applies_boxes["applies_task"].setChecked(True)  # editing clears the message
    assert inline_error(dialog) == ""
    dialog.accept()
    assert dialog.saved_id is not None


def test_a_duplicate_name_is_refused_even_with_other_case_niqqud_or_final_letters(session, qtbot, rtl_app):
    wt.create_work_type(session, "הַמְשִׁימָה שלי ץ")
    for variant in ("הַמְשִׁימָה שלי ץ", "  המשימה שלי ץ ", "המשימה שלי צ"):
        dialog = show(qtbot, WorkTypeDialog(session))
        dialog.name_edit.setText(variant)
        dialog.accept()
        assert dialog.saved_id is None, variant
        assert inline_error(dialog) == message_of("duplicate_name"), variant


def test_name_longer_than_the_limit_is_refused(session, qtbot, rtl_app):
    dialog = show(qtbot, WorkTypeDialog(session))
    dialog.name_edit.setText("א" * (wt.NAME_MAX + 1))
    dialog.accept()
    assert dialog.saved_id is None and inline_error(dialog) == message_of("too_long", limit=wt.NAME_MAX)
    dialog.name_edit.setText("א" * wt.NAME_MAX)
    dialog.accept()
    assert dialog.saved_id is not None


def test_every_progress_mode_has_a_label_and_a_one_line_explanation(session, qtbot, rtl_app):
    dialog = show(qtbot, WorkTypeDialog(session))
    offered = [dialog.mode_combo.itemData(i) for i in range(dialog.mode_combo.count())]
    assert offered == list(PROGRESS_MODES)
    assert len({progress_mode_label(mode) for mode in PROGRESS_MODES}) == len(PROGRESS_MODES)
    for index, mode in enumerate(PROGRESS_MODES):
        assert dialog.mode_combo.itemText(index) == progress_mode_label(mode)
        dialog.mode_combo.setCurrentIndex(index)
        assert dialog.mode_hint.text() == progress_mode_hint(mode) and "\n" not in dialog.mode_hint.text()
        assert re.search("[א-ת]", progress_mode_label(mode)) and re.search("[א-ת]", progress_mode_hint(mode))


def test_the_progress_mode_catalog_matches_the_constants_in_both_directions():
    from researchmanager.i18n.he_ui_worktypes import PART

    for prefix in ("wtdlg.mode.", "wtdlg.mode_hint."):
        assert {key.removeprefix(prefix) for key in PART if key.startswith(prefix)} == set(PROGRESS_MODES)


def test_every_progress_mode_can_be_saved(session, qtbot, rtl_app):
    for mode in PROGRESS_MODES:
        dialog = show(qtbot, WorkTypeDialog(session))
        dialog.name_edit.setText(unique())
        dialog.mode_combo.set_value(mode)
        dialog.accept()
        assert reload_type(session, dialog.saved_id)["default_progress_mode"] == mode


def test_edit_loads_the_stored_values_and_saves_changes(session, qtbot, rtl_app):
    category = make_category(session, "קטגוריה לעריכה")
    type_id = wt.create_work_type(
        session, unique("לעריכה"), description="ישן", applies_project=True, color="#b42318", icon="tool",
        default_category_id=category, default_progress_mode="manual",
    )  # fmt: skip
    dialog = show(qtbot, WorkTypeDialog(session, work_type_id=type_id))
    row = reload_type(session, type_id)
    assert dialog.windowTitle() == t("wtdlg.title_edit")
    assert dialog.name_edit.text() == row["name"] and dialog.description_edit.toPlainText() == "ישן"
    assert dialog.applies_boxes["applies_project"].isChecked() and dialog.applies_boxes["applies_task"].isChecked()
    assert not dialog.applies_boxes["applies_subproject"].isChecked()
    assert dialog.category_combo.value() == category and dialog.mode_combo.value() == "manual"
    assert dialog.color_picker.value() == "#b42318" and dialog.icon_picker.value() == "tool"
    assert not dialog.is_dirty()
    dialog.name_edit.setText("שם חדש לסוג")
    dialog.description_edit.setPlainText("")
    dialog.color_picker.set_value(None)
    dialog.category_combo.set_value(None)
    dialog.accept()
    after = reload_type(session, type_id)
    assert dialog.saved_id == type_id and after["name"] == "שם חדש לסוג" and after["description"] is None
    assert after["color"] is None and after["default_category_id"] is None and after["icon"] == "tool"


def test_saving_an_unchanged_type_writes_nothing(session, qtbot, rtl_app):
    type_id, _people = ensure_demo_type(session)
    before, stamp = audit_count(session.conn), reload_type(session, type_id)["updated_at"]
    dialog = show(qtbot, WorkTypeDialog(session, work_type_id=type_id))
    dialog.accept()
    assert dialog.result() == QDialog.DialogCode.Accepted and dialog.saved_id == type_id
    assert audit_count(session.conn) == before and reload_type(session, type_id)["updated_at"] == stamp


def test_renaming_a_type_to_its_own_name_with_other_spelling_is_allowed(session, qtbot, rtl_app):
    type_id = wt.create_work_type(session, "ניסוי א")
    dialog = show(qtbot, WorkTypeDialog(session, work_type_id=type_id))
    dialog.name_edit.setText("  ניסוי   א ")
    dialog.accept()
    assert dialog.saved_id == type_id and reload_type(session, type_id)["name"] == "ניסוי   א"


def test_renaming_to_the_name_of_another_live_type_is_refused(session, qtbot, rtl_app):
    other = wt.create_work_type(session, unique("אחר"))
    type_id = wt.create_work_type(session, unique("זה"))
    dialog = show(qtbot, WorkTypeDialog(session, work_type_id=type_id))
    dialog.name_edit.setText(reload_type(session, other)["name"])
    dialog.accept()
    assert dialog.saved_id is None and inline_error(dialog) == message_of("duplicate_name")


def test_a_kind_that_records_use_cannot_be_unticked(session, qtbot, rtl_app):
    type_id = wt.create_work_type(session, unique("בשימוש"), applies_project=True)
    make_task(session, type_id)
    dialog = show(qtbot, WorkTypeDialog(session, work_type_id=type_id))
    dialog.applies_boxes["applies_task"].setChecked(False)
    dialog.accept()
    assert dialog.saved_id is None
    assert inline_error(dialog) == message_of("worktype_applies_in_use", entity=t("worktype.entity.task"))
    assert reload_type(session, type_id)["applies_task"] == 1
    dialog.applies_boxes["applies_project"].setChecked(False)  # the other kind is free to go
    dialog.applies_boxes["applies_task"].setChecked(True)
    dialog.accept()
    assert dialog.saved_id == type_id and reload_type(session, type_id)["applies_project"] == 0


def test_an_archived_default_category_is_kept_but_not_offered_to_others(session, qtbot, rtl_app):
    old = make_category(session, "קטגוריה שהועברה לארכיון")
    type_id = wt.create_work_type(session, unique("עם קטגוריה"), default_category_id=old)
    from researchmanager.core import classification

    classification.archive_category(session, old)
    stored = show(qtbot, WorkTypeDialog(session, work_type_id=type_id))
    texts = [stored.category_combo.itemText(i) for i in range(stored.category_combo.count())]
    assert stored.category_combo.value() == old
    assert any("קטגוריה שהועברה לארכיון" in text and "בארכיון" in text for text in texts)
    stored.name_edit.setText("שם אחר לגמרי")
    stored.accept()
    assert reload_type(session, type_id)["default_category_id"] == old
    fresh = show(qtbot, WorkTypeDialog(session))
    assert not any("קטגוריה שהועברה לארכיון" in fresh.category_combo.itemText(i) for i in range(fresh.category_combo.count()))


def test_a_stored_colour_and_icon_the_pickers_do_not_offer_are_kept(session, qtbot, rtl_app):
    type_id = wt.create_work_type(session, unique("מותאם"), color="#123456", icon="bell")
    dialog = show(qtbot, WorkTypeDialog(session, work_type_id=type_id))
    assert dialog.color_picker.value() == "#123456"  # a custom chip appears for it
    dialog.name_edit.setText("שם מעודכן")
    dialog.accept()
    row = reload_type(session, type_id)
    assert row["color"] == "#123456" and row["icon"] == "bell"
    again = show(qtbot, WorkTypeDialog(session, work_type_id=type_id))
    again.color_picker.set_value(PALETTE[0][0])
    again.icon_picker.set_value("flask")
    again.accept()
    assert reload_type(session, type_id)["color"] == PALETTE[0][0] and reload_type(session, type_id)["icon"] == "flask"


def test_an_archived_type_opens_view_only_with_an_explanation(session, qtbot, rtl_app):
    type_id = wt.create_work_type(session, unique("בארכיון"))
    wt.archive_work_type(session, type_id)
    dialog = show(qtbot, WorkTypeDialog(session, work_type_id=type_id))
    assert dialog.read_only and dialog.save_button is None
    assert not dialog.name_edit.isEnabled() and not dialog.mode_combo.isEnabled()
    assert not any(box.isEnabled() for box in dialog.applies_boxes.values())
    assert t("wtdlg.archived_intro") in [label.text() for label in dialog.findChildren(QLabel)]
    dialog.name_edit.setText("x")  # even if code pushes a change, accept only closes
    dialog.accept()
    assert reload_type(session, type_id)["name"] != "x"


def test_a_read_only_session_opens_the_dialog_view_only_and_never_writes(ro_session, qtbot, rtl_app):
    type_id = wt.list_work_types(ro_session.conn)[0]["id"]
    before = audit_count(ro_session.conn)
    dialog = show(qtbot, WorkTypeDialog(ro_session, work_type_id=type_id))
    assert dialog.read_only and dialog.save_button is None and dialog.read_only_label.isVisibleTo(dialog)
    assert not any(w.isEnabled() for w in (dialog.name_edit, dialog.description_edit, dialog.category_combo))
    dialog.accept()
    assert audit_count(ro_session.conn) == before
    new = show(qtbot, WorkTypeDialog(ro_session))
    new.name_edit.setText(unique())
    with pytest.raises(ReadOnlyWorkspace):  # the service is the backstop even if the dialog were forced to save
        new.perform_save()


def test_closing_a_changed_dialog_asks_and_a_clean_one_does_not(session, qtbot, rtl_app, script):
    dialog = show(qtbot, WorkTypeDialog(session))
    dialog.reject()
    assert script.confirm_calls == [] and dialog.result() == QDialog.DialogCode.Rejected
    dialog = show(qtbot, WorkTypeDialog(session))
    dialog.name_edit.setText("משהו")
    script.confirms = [False, True]
    finished: list[int] = []
    dialog.finished.connect(finished.append)
    dialog.reject()  # keep editing
    assert len(script.confirm_calls) == 1 and finished == [] and dialog.is_dirty()
    dialog.reject()  # discard
    assert len(script.confirm_calls) == 2 and finished == [0]


def test_each_picker_change_makes_the_dialog_dirty(session, qtbot, rtl_app):
    for change in (
        lambda d: d.color_picker.set_value("#175cd3") or d.color_picker.value_changed.emit("#175cd3"),
        lambda d: d.mode_combo.setCurrentIndex(2),
        lambda d: d.applies_boxes["applies_project"].setChecked(True),
        lambda d: d.description_edit.setPlainText("א"),
    ):
        dialog = show(qtbot, WorkTypeDialog(session))
        assert not dialog.is_dirty()
        change(dialog)
        assert dialog.is_dirty()


def test_enter_in_the_name_saves_and_escape_cancels(session, qtbot, rtl_app, script):
    dialog = show(qtbot, WorkTypeDialog(session))
    dialog.show()
    qtbot.waitExposed(dialog)
    dialog.name_edit.setFocus()
    type_text(dialog.name_edit, "ניסוי מהמקלדת")
    qtbot.keyClick(dialog.name_edit, Qt.Key.Key_Return)
    assert dialog.result() == QDialog.DialogCode.Accepted and dialog.saved_id is not None
    cancelled = show(qtbot, WorkTypeDialog(session))
    cancelled.show()
    qtbot.waitExposed(cancelled)
    qtbot.keyClick(cancelled.name_edit, Qt.Key.Key_Escape)
    assert cancelled.result() == QDialog.DialogCode.Rejected and script.confirm_calls == []


def test_the_tab_order_follows_the_visual_order(session, qtbot, rtl_app):
    dialog = show(qtbot, WorkTypeDialog(session))
    dialog.show()
    qtbot.waitExposed(dialog)
    chain, widget = [], dialog.name_edit
    for _ in range(60):
        chain.append(widget)
        widget = widget.nextInFocusChain()
        if widget is dialog.name_edit:
            break
    wanted = [dialog.name_edit, dialog.description_edit, *dialog.applies_boxes.values(), dialog.category_combo,
              dialog.mode_combo]  # fmt: skip
    positions = [chain.index(widget) for widget in wanted]
    assert positions == sorted(positions)


# ================================================================================================ duplicate and flows


def test_the_duplicate_dialog_suggests_the_copy_name_and_duplicates_with_fields(session, qtbot, rtl_app):
    type_id, _people = ensure_demo_type(session)
    dialog = show(qtbot, TypeNameDialog(session, type_id))
    assert dialog.name_edit.text() == t("worktype.copy_name", name=DEMO_TYPE_NAME)
    assert dialog.name_edit.selectedText() == dialog.name_edit.text()
    dialog.name_edit.setText("עותק לבדיקה")
    dialog.accept()
    copy = dialog.saved_id
    assert copy is not None and copy != type_id and reload_type(session, copy)["name"] == "עותק לבדיקה"
    assert live_labels(session, copy) == live_labels(session, type_id)
    assert reload_type(session, copy)["is_builtin"] == 0


def test_duplicate_flow_returns_the_new_id_and_a_taken_name_stays_inline(session, qtbot, rtl_app, script):
    type_id = ensure_type(session, unique("מקור"))
    seen: list[str] = []

    def first_taken_then_free(dialog):
        dialog.name_edit.setText(reload_type(session, type_id)["name"])
        dialog.accept()
        seen.append(inline_error(dialog))
        dialog.name_edit.setText(unique("העתק חופשי"))
        dialog.accept()

    script.action = first_taken_then_free
    new_id = duplicate_type_flow(None, session, type_id)
    assert seen == [message_of("duplicate_name")] and new_id is not None and new_id != type_id


def test_duplicate_flow_cancelled_creates_nothing(session, qtbot, rtl_app, script):
    type_id = ensure_type(session, unique("מקור"))
    before = len(wt.list_work_types(session.conn, include_archived=True))
    script.action = lambda dialog: dialog.reject()
    assert duplicate_type_flow(None, session, type_id) is None
    assert len(wt.list_work_types(session.conn, include_archived=True)) == before


def test_duplicate_flow_in_a_read_only_session_shows_the_refusal(ro_session, rtl_app, script):
    type_id = wt.list_work_types(ro_session.conn)[0]["id"]
    assert duplicate_type_flow(None, ro_session, type_id) is None
    assert script.errors == [ReadOnlyWorkspace().user_message()] and script.opened == []


def test_duplicate_of_an_archived_type_is_allowed(session, qtbot, rtl_app, script):
    type_id = wt.create_work_type(session, unique("ישן"))
    make_field(session, type_id, "text", "שדה")
    wt.archive_work_type(session, type_id)
    script.action = lambda dialog: dialog.accept()
    copy = duplicate_type_flow(None, session, type_id)
    assert copy is not None and reload_type(session, copy)["archived_at"] is None
    assert live_labels(session, copy) == ["שדה"]


def test_edit_flow_creates_edits_and_cancels(session, rtl_app, script):
    def create(dialog):
        dialog.name_edit.setText("סוג מהזרימה")
        dialog.accept()

    script.action = create
    new_id = edit_type_flow(None, session)
    assert new_id is not None and reload_type(session, new_id)["name"] == "סוג מהזרימה"
    assert isinstance(script.opened[-1], WorkTypeDialog) and script.opened[-1].work_type_id is None
    script.action = lambda dialog: dialog.reject()
    assert edit_type_flow(None, session, new_id) is None
    assert script.opened[-1].work_type_id == new_id


def test_edit_flow_for_a_type_that_does_not_exist_shows_the_error(session, rtl_app, script):
    assert edit_type_flow(None, session, 999_999) is None
    assert script.errors and script.opened == []


# ================================================================================================ field dialog


def new_field(session, qtbot, type_id: int | None = None, **kwargs) -> FieldDialog:
    type_id = type_id or make_type(session)
    return show(qtbot, FieldDialog(session, type_id, **kwargs))


def saved_spec(session, dialog):
    assert dialog.result() == QDialog.DialogCode.Accepted, inline_error(dialog)
    return wt.get_field(session.conn, dialog.saved_field_id)


def test_the_type_combo_offers_every_data_type_in_hebrew(session, qtbot, rtl_app):
    dialog = new_field(session, qtbot)
    offered = [(dialog.type_combo.itemData(i), dialog.type_combo.itemText(i)) for i in range(dialog.type_combo.count())]
    assert offered == wt.field_type_choices() and [name for name, _ in offered] == list(FIELD_TYPES)
    assert all(re.search("[א-ת]", text) for _name, text in offered)


@pytest.mark.parametrize("data_type", FIELD_TYPES)
def test_every_data_type_can_be_created_with_the_basics(session, qtbot, rtl_app, data_type):
    type_id = make_type(session)
    dialog = new_field(session, qtbot, type_id)
    dialog.label_edit.setText(f"שדה {data_type}")
    dialog.type_combo.set_value(data_type)
    dialog.help_edit.setPlainText("עזרה לשדה")
    dialog.required_box.setChecked(True)
    dialog.accept()
    spec = saved_spec(session, dialog)
    assert (spec.label, spec.data_type, spec.help, spec.required) == (f"שדה {data_type}", data_type, "עזרה לשדה", True)
    assert re.fullmatch(r"f\d+", spec.key) and spec.unit is None and spec.default is None and not spec.rules
    assert [s.id for s in wt.describe_fields(session.conn, type_id)] == [spec.id]


def test_each_data_type_shows_only_its_own_controls(session, qtbot, rtl_app):
    dialog = new_field(session, qtbot)
    dialog.show()
    qtbot.waitExposed(dialog)

    def visible(*widgets) -> list[bool]:
        return [w.isVisibleTo(dialog) for w in widgets]

    controls = (dialog.unit_edit, dialog.min_number, dialog.min_date, dialog.max_length, dialog.choices_editor)
    expected = {
        "text": (False, False, False, True, False), "longtext": (False, False, False, True, False),
        "number": (True, True, False, False, False), "date": (False, False, True, False, False),
        "bool": (False,) * 5, "choice": (False, False, False, False, True), "multichoice": (False, False, False, False, True),
        "person": (False,) * 5, "resource": (False,) * 5,
    }  # fmt: skip
    for data_type, flags in expected.items():
        dialog.type_combo.set_value(data_type)
        assert tuple(visible(*controls)) == flags, data_type
        defaults = {name: editor.widget.isVisibleTo(dialog) for name, editor in dialog._defaults.items()}
        assert [n for n, shown in defaults.items() if shown] == ([] if data_type == "resource" else [data_type]), data_type
        assert dialog.default_holder.isVisibleTo(dialog) == (data_type != "resource")


def test_text_field_with_a_length_rule_and_default(session, qtbot, rtl_app):
    dialog = new_field(session, qtbot)
    dialog.label_edit.setText("קוד ניסוי")
    dialog.max_length.set_value(12)
    dialog.default_editor("text").set_value("ללא קוד")
    dialog.accept()
    spec = saved_spec(session, dialog)
    assert dict(spec.rules) == {"max_length": 12} and spec.default == "ללא קוד"


@pytest.mark.parametrize(("typed", "ok"), [("1", True), ("1000", True), ("0", False), ("1001", False), ("-3", False),
                                           ("2.5", False), ("abc", False)])  # fmt: skip
def test_text_length_rule_boundaries(session, qtbot, rtl_app, typed, ok):
    dialog = new_field(session, qtbot)
    dialog.label_edit.setText("טקסט")
    dialog.max_length.edit.setText(typed)
    dialog.accept()
    if ok:
        assert dict(saved_spec(session, dialog).rules) == {"max_length": int(typed)}
    else:
        assert dialog.saved_field_id is None
        assert inline_error(dialog) == t("fielddlg.err_length", limit=wt.TEXT_MAX)


def test_longtext_length_limit_is_the_larger_one(session, qtbot, rtl_app):
    dialog = new_field(session, qtbot)
    dialog.label_edit.setText("ארוך")
    dialog.type_combo.set_value("longtext")
    dialog.max_length.set_value(wt.LONGTEXT_MAX + 1)
    dialog.accept()
    assert dialog.saved_field_id is None and inline_error(dialog) == t("fielddlg.err_length", limit=wt.LONGTEXT_MAX)
    dialog.max_length.set_value(wt.LONGTEXT_MAX)
    dialog.accept()
    assert dict(saved_spec(session, dialog).rules) == {"max_length": wt.LONGTEXT_MAX}


def test_an_empty_length_rule_means_no_limit(session, qtbot, rtl_app):
    dialog = new_field(session, qtbot)
    dialog.label_edit.setText("ללא הגבלה")
    dialog.accept()
    assert dict(saved_spec(session, dialog).rules) == {}


def test_number_field_with_unit_bounds_and_default(session, qtbot, rtl_app):
    dialog = new_field(session, qtbot)
    dialog.label_edit.setText("טמפרטורה")
    dialog.type_combo.set_value("number")
    dialog.unit_edit.setText("°C")
    dialog.min_number.set_value(-80)
    dialog.max_number.set_value(200.5)
    dialog.default_editor("number").set_value(25)
    dialog.accept()
    spec = saved_spec(session, dialog)
    assert spec.unit == "°C" and dict(spec.rules) == {"min": -80, "max": 200.5} and spec.default == 25
    assert isinstance(spec.rules["min"], int)  # whole numbers are stored as integers


def test_the_default_number_input_follows_the_unit(session, qtbot, rtl_app):
    dialog = new_field(session, qtbot)
    dialog.type_combo.set_value("number")
    number = dialog.default_editor("number").widget
    assert not number.unit_label.isVisibleTo(dialog)
    dialog.unit_edit.setText("מ״ל")
    assert number.unit_label.text() == ltr("מ״ל")
    dialog.unit_edit.setText("")
    assert number.unit_label.text() == ""


def test_number_bounds_may_be_equal_or_zero_or_negative(session, qtbot, rtl_app):
    dialog = new_field(session, qtbot)
    dialog.label_edit.setText("נקודה")
    dialog.type_combo.set_value("number")
    dialog.min_number.set_value(0)
    dialog.max_number.set_value(0)
    dialog.accept()
    assert dict(saved_spec(session, dialog).rules) == {"min": 0, "max": 0}


@pytest.mark.parametrize(
    ("low", "high", "message"),
    [("5", "4", "fielddlg.err_range"), ("1.5", "1.4", "fielddlg.err_range"), ("x", "", "fielddlg.err_number"),
     ("", "1e3", "fielddlg.err_number"), ("1,5", "", "fielddlg.err_number")],
)  # fmt: skip
def test_number_rule_mistakes_are_shown_inline(session, qtbot, rtl_app, low, high, message):
    dialog = new_field(session, qtbot)
    dialog.label_edit.setText("מספר")
    dialog.type_combo.set_value("number")
    dialog.min_number.edit.setText(low)
    dialog.max_number.edit.setText(high)
    dialog.accept()
    assert dialog.saved_field_id is None and inline_error(dialog) == t(message)


def test_a_default_that_breaks_the_rules_is_refused_by_the_service_inline(session, qtbot, rtl_app):
    dialog = new_field(session, qtbot)
    dialog.label_edit.setText("תחום")
    dialog.type_combo.set_value("number")
    dialog.min_number.set_value(1)
    dialog.max_number.set_value(10)
    dialog.default_editor("number").set_value(11)
    dialog.accept()
    assert dialog.saved_field_id is None
    assert inline_error(dialog) == message_of("fieldvalue_too_large", field="תחום", limit="10")
    assert live_labels(session, dialog.work_type_id) == []  # nothing half-created


def test_a_number_default_that_is_not_a_number_is_refused_inline(session, qtbot, rtl_app):
    dialog = new_field(session, qtbot)
    dialog.label_edit.setText("מספר")
    dialog.type_combo.set_value("number")
    dialog.default_editor("number").widget.edit.setText("abc")
    dialog.accept()
    assert dialog.saved_field_id is None and inline_error(dialog) == t("fielddlg.err_number")


def test_unit_is_only_saved_for_numbers(session, qtbot, rtl_app):
    dialog = new_field(session, qtbot)
    dialog.label_edit.setText("טקסט עם יחידה")
    dialog.unit_edit.setText("ק״ג")  # typed while number was selected, then the type changed
    dialog.accept()
    assert saved_spec(session, dialog).unit is None


def test_date_field_with_bounds_and_default(session, qtbot, rtl_app):
    dialog = new_field(session, qtbot)
    dialog.label_edit.setText("תאריך ביצוע")
    dialog.type_combo.set_value("date")
    dialog.min_date.set_date_iso("2020-01-01")
    dialog.max_date.set_date_iso("2030-12-31")
    dialog.default_editor("date").set_value("2025-06-15")
    dialog.accept()
    spec = saved_spec(session, dialog)
    assert dict(spec.rules) == {"min": "2020-01-01", "max": "2030-12-31"} and spec.default == "2025-06-15"


def test_date_bounds_in_the_wrong_order_are_refused_and_equal_ones_allowed(session, qtbot, rtl_app):
    dialog = new_field(session, qtbot)
    dialog.label_edit.setText("תאריך")
    dialog.type_combo.set_value("date")
    dialog.min_date.set_date_iso("2026-05-02")
    dialog.max_date.set_date_iso("2026-05-01")
    dialog.accept()
    assert dialog.saved_field_id is None and inline_error(dialog) == t("fielddlg.err_date_range")
    dialog.max_date.set_date_iso("2026-05-02")
    dialog.accept()
    assert dict(saved_spec(session, dialog).rules) == {"min": "2026-05-02", "max": "2026-05-02"}


def test_the_date_inputs_are_nullable_date_edits(session, qtbot, rtl_app):
    dialog = new_field(session, qtbot)
    assert isinstance(dialog.min_date, NullableDateEdit) and isinstance(dialog.max_date, NullableDateEdit)
    assert isinstance(dialog.min_number, NumberInput) and isinstance(dialog.max_length, NumberInput)


def test_bool_default_can_be_yes_no_or_unanswered(session, qtbot, rtl_app):
    for answer in (True, False, None):
        dialog = new_field(session, qtbot)
        dialog.label_edit.setText(unique("כן או לא"))
        dialog.type_combo.set_value("bool")
        dialog.default_editor("bool").set_value(answer)
        dialog.accept()
        assert saved_spec(session, dialog).default is answer


def test_person_default_offers_only_active_people(session, qtbot, rtl_app):
    people = ensure_demo_type(session)[1]
    dialog = new_field(session, qtbot)
    dialog.label_edit.setText("אחראי")
    dialog.type_combo.set_value("person")
    combo = dialog.default_editor("person").widget
    texts = [combo.itemText(i) for i in range(combo.count())]
    assert "דנה כהן" in texts and "רונית שלום" not in texts  # the archived demo person is not offered
    combo.set_value(people["דנה כהן"])
    dialog.accept()
    assert saved_spec(session, dialog).default == people["דנה כהן"]


def test_the_people_provider_can_be_injected(session, qtbot, rtl_app):
    from researchmanager.ui.widgets.metadata_form import PersonOption

    dialog = show(qtbot, FieldDialog(session, make_type(session), people=lambda: [PersonOption(77, "אדם מדומה")]))
    dialog.type_combo.set_value("person")
    combo = dialog.default_editor("person").widget
    assert [combo.itemText(i) for i in range(combo.count())][-1] == "אדם מדומה"


def test_resource_field_has_no_default_and_no_rules(session, qtbot, rtl_app):
    dialog = new_field(session, qtbot)
    dialog.label_edit.setText("קישור")
    dialog.type_combo.set_value("resource")
    assert dialog.default_editor("resource") is None
    dialog.accept()
    spec = saved_spec(session, dialog)
    assert spec.data_type == "resource" and spec.default is None


def test_a_blank_label_and_a_duplicate_label_are_refused_inline(session, qtbot, rtl_app):
    type_id = make_type(session)
    make_field(session, type_id, "text", "שם קיים")
    dialog = new_field(session, qtbot, type_id)
    dialog.accept()
    assert inline_error(dialog) == t("error.required")
    for variant in ("שם קיים", "  שֵׁם קיים "):
        dialog.label_edit.setText(variant)
        dialog.accept()
        assert dialog.saved_field_id is None and inline_error(dialog) == message_of("duplicate_name"), variant
    assert live_labels(session, type_id) == ["שם קיים"]


def test_an_archived_field_does_not_block_its_label(session, qtbot, rtl_app):
    type_id = make_type(session)
    old = make_field(session, type_id, "text", "שם שהוחלף")
    wt.archive_field(session, old)
    dialog = new_field(session, qtbot, type_id)
    dialog.label_edit.setText("שם שהוחלף")
    dialog.accept()
    assert saved_spec(session, dialog).label == "שם שהוחלף"


# ---- the stable key


def test_the_key_is_generated_by_the_service_and_shown_ltr(session, qtbot, rtl_app):
    dialog = new_field(session, qtbot)
    assert dialog.key_edit.layoutDirection() == Qt.LayoutDirection.LeftToRight
    assert not dialog.key_edit.isReadOnly() and dialog.key_edit.text() == ""
    assert dialog.key_edit.placeholderText() == t("fielddlg.key_placeholder")
    dialog.label_edit.setText("עברית")
    dialog.accept()
    assert re.fullmatch(r"f\d+", saved_spec(session, dialog).key)
    second = new_field(session, qtbot, dialog.work_type_id)
    second.label_edit.setText("Sample ID")
    second.accept()
    assert saved_spec(session, second).key == "sample_id"  # an ASCII label gives a readable key


def test_a_key_typed_while_creating_is_used_and_validated(session, qtbot, rtl_app):
    type_id = make_type(session)
    dialog = new_field(session, qtbot, type_id)
    dialog.label_edit.setText("עם מפתח")
    for bad in ("A", "a", "1ab", "ab c", "ab-c", "אבג", "x" * (wt.KEY_MAX + 1)):
        dialog.key_edit.setText(bad)
        dialog.accept()
        assert dialog.saved_field_id is None and inline_error(dialog) == message_of("worktype_key_invalid"), bad
    dialog.key_edit.setText("  exp_id_2 ")
    dialog.accept()
    assert saved_spec(session, dialog).key == "exp_id_2"
    clash = new_field(session, qtbot, type_id)
    clash.label_edit.setText("שדה נוסף")
    clash.key_edit.setText("exp_id_2")
    clash.accept()
    assert clash.saved_field_id is None and inline_error(clash) == message_of("worktype_key_duplicate")


def test_the_key_hint_explains_that_keys_are_permanent(session, qtbot, rtl_app):
    new = new_field(session, qtbot)
    assert t("fielddlg.key_hint_new") in [label.text() for label in new.findChildren(QLabel)]
    type_id, _ = ensure_demo_type(session)
    spec = next(s for s in wt.describe_fields(session.conn, type_id) if s.key == "runs")
    edit = show(qtbot, FieldDialog(session, type_id, field_id=spec.id))
    assert edit.key_edit.isReadOnly() and edit.key_edit.text() == "runs"
    assert t("fielddlg.key_hint_saved") in [label.text() for label in edit.findChildren(QLabel)]


# ---- editing a saved field


def demo_field(session, key: str):
    type_id, _people = ensure_demo_type(session)
    return type_id, next(s for s in wt.describe_fields(session.conn, type_id, True) if s.key == key)


def test_edit_loads_everything_and_locks_key_and_type(session, qtbot, rtl_app):
    type_id, spec = demo_field(session, "temperature")
    dialog = show(qtbot, FieldDialog(session, type_id, field_id=spec.id))
    assert dialog.windowTitle() == t("fielddlg.title_edit") and not dialog.is_new
    assert dialog.label_edit.text() == "טמפרטורת ריצה" and dialog.key_edit.text() == "temperature"
    assert dialog.data_type() == "number" and not dialog.type_combo.isEnabled()
    assert t("fielddlg.type_locked_hint") in [label.text() for label in dialog.findChildren(QLabel)]
    assert dialog.unit_edit.text() == "°C" and dialog.help_edit.toPlainText() == "בין מינוס 80 ל-200."
    assert (dialog.min_number.value(), dialog.max_number.value()) == (-80.0, 200.0)
    assert not dialog.required_box.isChecked() and not dialog.is_dirty()


def test_edit_a_number_field_changes_label_unit_rules_default_and_required(session, qtbot, rtl_app):
    type_id, spec = demo_field(session, "runs")
    dialog = show(qtbot, FieldDialog(session, type_id, field_id=spec.id))
    assert dialog.default_editor("number").value() == 3.0 and dialog.min_number.value() == 1.0
    dialog.label_edit.setText("מספר חזרות מתוכנן")
    dialog.unit_edit.setText("ריצות")
    dialog.max_number.set_value(20)
    dialog.default_editor("number").set_value(None)
    dialog.required_box.setChecked(True)
    dialog.accept()
    after = wt.get_field(session.conn, spec.id)
    assert dialog.saved_field_id == spec.id
    assert (after.label, after.unit, after.required, after.default) == ("מספר חזרות מתוכנן", "ריצות", True, None)
    assert dict(after.rules) == {"min": 1, "max": 20} and (after.key, after.data_type) == ("runs", "number")


def test_tightening_a_rule_that_the_default_breaks_is_refused_with_the_service_message(session, qtbot, rtl_app):
    type_id, spec = demo_field(session, "runs")  # default 3, min 1
    dialog = show(qtbot, FieldDialog(session, type_id, field_id=spec.id))
    dialog.min_number.set_value(5)
    dialog.accept()
    assert dialog.saved_field_id is None and "5" in inline_error(dialog)
    assert wt.get_field(session.conn, spec.id).rules["min"] == 1


def test_saving_an_unchanged_field_writes_nothing(session, qtbot, rtl_app):
    for key in ("exp_id", "temperature", "run_date", "calibrated", "equipment", "outcome", "operator", "raw_data"):
        type_id, spec = demo_field(session, key)
        before = audit_count(session.conn)
        dialog = show(qtbot, FieldDialog(session, type_id, field_id=spec.id))
        dialog.accept()
        assert dialog.result() == QDialog.DialogCode.Accepted and dialog.saved_field_id == spec.id, key
        assert wt.get_field(session.conn, spec.id) == spec, key
        assert audit_count(session.conn) == before, key


def test_clearing_help_unit_and_rules_removes_them(session, qtbot, rtl_app):
    type_id, spec = demo_field(session, "temperature")
    dialog = show(qtbot, FieldDialog(session, type_id, field_id=spec.id))
    dialog.help_edit.setPlainText("")
    dialog.unit_edit.setText("")
    dialog.min_number.set_value(None)
    dialog.max_number.set_value(None)
    dialog.accept()
    after = wt.get_field(session.conn, spec.id)
    assert after.help is None and after.unit is None and dict(after.rules) == {}


def test_a_stored_date_rule_and_text_rule_are_loaded(session, qtbot, rtl_app):
    type_id, spec = demo_field(session, "run_date")
    dialog = show(qtbot, FieldDialog(session, type_id, field_id=spec.id))
    assert dialog.min_date.date_iso() == "2020-01-01" and dialog.max_date.date_iso() is None
    type_id, spec = demo_field(session, "exp_id")
    dialog = show(qtbot, FieldDialog(session, type_id, field_id=spec.id))
    assert dialog.max_length.value() == 40.0 and dialog.max_length.text() == "40"


def test_the_field_must_belong_to_the_type(session, qtbot, rtl_app):
    _type_id, spec = demo_field(session, "runs")
    with pytest.raises(ValueError):
        FieldDialog(session, make_type(session), field_id=spec.id)


# ---- choice fields through the dialog


def option_texts(dialog) -> list[str]:
    editor = dialog.choices_editor
    return [editor.list.item(row).text() for row in range(editor.list.count())]


def test_create_a_choice_field_with_options_colours_order_and_default(session, qtbot, rtl_app):
    dialog = new_field(session, qtbot)
    dialog.label_edit.setText("סטטוס דגימה")
    dialog.type_combo.set_value("choice")
    editor = dialog.choices_editor
    for label in ("טרייה", "קפואה", "מיובשת"):
        assert editor.add_choice(label)
    first, second, third = (d.token for d in editor.drafts())
    editor.recolor_choice(second, "#175cd3")
    editor.move_choice(third, -1)  # order: טרייה, מיובשת, קפואה
    dialog.default_editor("choice").set_value(second)
    dialog.accept()
    spec = saved_spec(session, dialog)
    assert [c.label for c in spec.choices] == ["טרייה", "מיובשת", "קפואה"]
    assert [c.color for c in spec.choices] == [None, None, "#175cd3"]
    assert spec.default == spec.choices[2].key
    assert first != second != third


def test_create_a_multichoice_field_with_several_defaults(session, qtbot, rtl_app):
    dialog = new_field(session, qtbot)
    dialog.label_edit.setText("ציוד")
    dialog.type_combo.set_value("multichoice")
    for label in ("מיקרוסקופ", "צנטריפוגה", "תנור"):
        dialog.choices_editor.add_choice(label)
    tokens = [d.token for d in dialog.choices_editor.drafts()]
    dialog.default_editor("multichoice").set_value([tokens[0], tokens[2]])
    dialog.accept()
    spec = saved_spec(session, dialog)
    assert spec.default == (spec.choices[0].key, spec.choices[2].key)


def test_the_default_input_lists_the_live_options_as_they_change(session, qtbot, rtl_app):
    dialog = new_field(session, qtbot)
    dialog.type_combo.set_value("choice")
    combo = dialog.default_editor("choice").widget
    assert combo.count() == 1  # only "none"
    dialog.choices_editor.add_choice("אחת")
    dialog.choices_editor.add_choice("שתיים")
    assert [combo.itemText(i) for i in range(combo.count())][1:] == ["אחת", "שתיים"]
    dialog.choices_editor.rename_choice(dialog.choices_editor.drafts()[0].token, "ראשונה")
    assert combo.itemText(1) == "ראשונה"


def test_a_choice_field_without_options_can_be_saved_and_gets_them_later(session, qtbot, rtl_app):
    dialog = new_field(session, qtbot)
    dialog.label_edit.setText("ריק בינתיים")
    dialog.type_combo.set_value("choice")
    dialog.accept()
    spec = saved_spec(session, dialog)
    assert spec.choices == () and spec.default is None
    edit = show(qtbot, FieldDialog(session, spec.work_type_id, field_id=spec.id))
    edit.choices_editor.add_choice("חדשה")
    edit.accept()
    assert [c.label for c in wt.get_field(session.conn, spec.id).choices] == ["חדשה"]


def test_edit_choices_rename_recolor_reorder_archive_and_restore(session, qtbot, rtl_app):
    type_id, spec = demo_field(session, "equipment")
    assert [(c.label, c.archived) for c in spec.choices] == [
        ("מיקרוסקופ", False), ("צנטריפוגה", False), ("ספקטרופוטומטר", False), ("תנור ייבוש", True),
    ]  # fmt: skip
    dialog = show(qtbot, FieldDialog(session, type_id, field_id=spec.id))
    editor = dialog.choices_editor
    drafts = {d.label: d.token for d in editor.drafts()}
    assert option_texts(dialog)[-1] == t("metaform.archived_label", label="תנור ייבוש")
    editor.rename_choice(drafts["מיקרוסקופ"], "מיקרוסקופ אופטי")
    editor.recolor_choice(drafts["צנטריפוגה"], "#b42318")
    editor.move_choice(drafts["ספקטרופוטומטר"], -1)
    editor.toggle_archive(drafts["מיקרוסקופ"])  # archive: the pending rename is dropped (archived options are frozen)
    editor.toggle_archive(drafts["תנור ייבוש"])  # restore
    dialog.accept()
    after = wt.get_field(session.conn, spec.id)
    live = [c for c in after.choices if not c.archived]
    assert [c.label for c in live] == ["ספקטרופוטומטר", "צנטריפוגה", "תנור ייבוש"]
    assert live[1].color == "#b42318"
    archived = [c for c in after.choices if c.archived]
    assert [c.label for c in archived] == ["מיקרוסקופ"]  # the label is the old one: archiving froze it


def test_archiving_the_default_option_drops_the_default_immediately_and_on_save(session, qtbot, rtl_app):
    type_id, spec = demo_field(session, "outcome")
    assert spec.default == spec.choices[0].key
    dialog = show(qtbot, FieldDialog(session, type_id, field_id=spec.id))
    combo = dialog.default_editor("choice").widget
    assert combo.currentText() == "הצליח"
    dialog.choices_editor.toggle_archive(dialog.choices_editor.drafts()[0].token)
    assert combo.value() is None and "הצליח" not in [combo.itemText(i) for i in range(combo.count())]
    dialog.accept()
    assert wt.get_field(session.conn, spec.id).default is None


def test_an_option_in_use_is_archived_never_deleted(session, qtbot, rtl_app):
    type_id = make_type(session)
    field_id, ids = make_choice_field(session, type_id, ("אלף", "בית"), label="בחירה בשימוש", key="used")
    task = make_task(session, type_id)
    wt.set_values(session, "task", task, {"used": ids[0]})
    dialog = show(qtbot, FieldDialog(session, type_id, field_id=field_id))
    editor = dialog.choices_editor
    first = editor.drafts()[0]
    assert editor.toggle_archive(first.token)
    assert editor.draft(first.token).archived and editor.draft(first.token) in editor.drafts()  # still in the list
    dialog.accept()
    assert wt.get_field(session.conn, field_id).choice(ids[0]).archived
    assert wt.get_values(session.conn, "task", task) == {field_id: ids[0]}  # the stored value is untouched


def test_a_failing_service_call_rolls_the_whole_save_back(session, qtbot, rtl_app, monkeypatch):
    type_id, spec = demo_field(session, "equipment")
    dialog = show(qtbot, FieldDialog(session, type_id, field_id=spec.id))
    dialog.label_edit.setText("ציוד מעודכן")
    dialog.choices_editor.add_choice("חדש לגמרי")
    dialog.choices_editor.recolor_choice(dialog.choices_editor.drafts()[0].token, "#18794e")

    def boom(*args, **kwargs):
        raise ValidationError("worktype_reorder_mismatch")

    monkeypatch.setattr(wt, "reorder_choices", boom)
    dialog.accept()
    assert dialog.saved_field_id is None and inline_error(dialog) == message_of("worktype_reorder_mismatch")
    after = wt.get_field(session.conn, spec.id)
    assert after.label == spec.label and after.choices == spec.choices  # field, new option and colour: all undone
    monkeypatch.undo()
    dialog.accept()  # the user can simply try again
    assert wt.get_field(session.conn, spec.id).label == "ציוד מעודכן"


def test_the_dialog_stays_dirty_after_a_refused_save(session, qtbot, rtl_app, script):
    type_id = make_type(session)
    make_field(session, type_id, "text", "תפוס")
    dialog = new_field(session, qtbot, type_id)
    dialog.label_edit.setText("תפוס")
    dialog.accept()
    assert dialog.is_dirty()
    script.confirms = [True]
    dialog.reject()
    assert len(script.confirm_calls) == 1


def test_editing_only_the_options_marks_the_dialog_dirty(session, qtbot, rtl_app, script):
    type_id, spec = demo_field(session, "outcome")
    dialog = show(qtbot, FieldDialog(session, type_id, field_id=spec.id))
    assert not dialog.is_dirty()
    dialog.choices_editor.add_choice("נוספת")
    assert dialog.is_dirty()
    script.confirms = [True]
    dialog.reject()
    assert script.confirm_calls and "נוספת" not in [c.label for c in wt.get_field(session.conn, spec.id).choices]


# ---- view-only modes


def test_an_archived_field_or_type_opens_view_only(session, qtbot, rtl_app):
    type_id, spec = demo_field(session, "legacy_serial")
    assert spec.archived
    dialog = show(qtbot, FieldDialog(session, type_id, field_id=spec.id))
    assert dialog.read_only and dialog.save_button is None and not dialog.label_edit.isEnabled()
    assert t("fielddlg.archived_intro") in [label.text() for label in dialog.findChildren(QLabel)]
    archived_type = wt.create_work_type(session, unique("סוג בארכיון"))
    live = make_field(session, archived_type, "choice", "בחירה")
    wt.archive_work_type(session, archived_type)
    other = show(qtbot, FieldDialog(session, archived_type, field_id=live))
    assert other.read_only and not other.choices_editor.input.isEnabled()
    creating = show(qtbot, FieldDialog(session, archived_type))
    assert creating.read_only


def test_a_read_only_session_shows_the_field_and_refuses_to_save(ro_session, qtbot, rtl_app):
    type_id = next(row["id"] for row in wt.list_work_types(ro_session.conn) if wt.describe_fields(ro_session.conn, row["id"]))
    spec = wt.describe_fields(ro_session.conn, type_id)[0]
    dialog = show(qtbot, FieldDialog(ro_session, type_id, field_id=spec.id))
    assert dialog.read_only and dialog.read_only_label.isVisibleTo(dialog) and dialog.save_button is None
    assert not any(w.isEnabled() for w in (dialog.label_edit, dialog.help_edit, dialog.required_box, dialog.type_combo))
    assert not dialog.choices_editor.add_button.isEnabled()
    before = audit_count(ro_session.conn)
    dialog.accept()
    assert audit_count(ro_session.conn) == before
    with pytest.raises(ReadOnlyWorkspace):
        dialog.perform_save()


def test_the_new_field_dialog_in_a_read_only_session_cannot_create(ro_session, qtbot, rtl_app):
    type_id = wt.list_work_types(ro_session.conn)[0]["id"]
    dialog = show(qtbot, FieldDialog(ro_session, type_id))
    assert dialog.read_only
    dialog.label_edit.setText("חדש")
    with pytest.raises(ReadOnlyWorkspace):
        dialog.perform_save()
    assert "חדש" not in live_labels(ro_session, type_id)


# ---- keyboard


def test_keyboard_only_creation_of_a_field(session, qtbot, rtl_app):
    dialog = new_field(session, qtbot)
    dialog.show()
    qtbot.waitExposed(dialog)
    dialog.label_edit.setFocus()
    type_text(dialog.label_edit, "שדה מהמקלדת")
    qtbot.keyClick(dialog.label_edit, Qt.Key.Key_Return)
    assert dialog.result() == QDialog.DialogCode.Accepted
    assert saved_spec(session, dialog).label == "שדה מהמקלדת"


def test_enter_in_the_new_option_box_adds_the_option_and_does_not_save_the_dialog(session, qtbot, rtl_app):
    dialog = new_field(session, qtbot)
    dialog.show()
    qtbot.waitExposed(dialog)
    dialog.label_edit.setText("עם אפשרויות")
    dialog.type_combo.set_value("choice")
    box = dialog.choices_editor.input
    box.setFocus()
    type_text(box, "אפשרות ראשונה")
    qtbot.keyClick(box, Qt.Key.Key_Return)
    assert dialog.result() != QDialog.DialogCode.Accepted and dialog.saved_field_id is None
    assert option_texts(dialog) == ["אפשרות ראשונה"] and box.text() == ""
    type_text(box, "שנייה")
    qtbot.keyClick(box, Qt.Key.Key_Enter)
    assert option_texts(dialog) == ["אפשרות ראשונה", "שנייה"]
    assert wt.describe_fields(session.conn, dialog.work_type_id) == []  # nothing is written until Save


def test_the_tab_order_of_the_field_dialog_follows_its_rows(session, qtbot, rtl_app):
    dialog = new_field(session, qtbot)
    dialog.show()
    qtbot.waitExposed(dialog)
    chain, widget = [], dialog.label_edit
    for _ in range(120):
        chain.append(widget)
        widget = widget.nextInFocusChain()
        if widget is dialog.label_edit:
            break
    wanted = [dialog.label_edit, dialog.key_edit, dialog.type_combo, dialog.help_edit, dialog.required_box]
    positions = [chain.index(widget) for widget in wanted]
    assert positions == sorted(positions)


def test_user_defined_names_in_messages_are_never_shown_as_rich_text(session, qtbot, rtl_app):
    """A field called ``<img src=//host/x.png>`` must neither render as HTML nor make Qt load the path it names."""
    hostile = "<img src=//host/x.png> & <b>סכנה</b>"
    dialog = new_field(session, qtbot)
    dialog.label_edit.setText(hostile)
    dialog.type_combo.set_value("number")
    dialog.min_number.set_value(1)
    dialog.max_number.set_value(10)
    dialog.default_editor("number").set_value(11)
    dialog.accept()
    assert dialog.saved_field_id is None and hostile in inline_error(dialog)  # the service quotes the label
    assert dialog.error_label.textFormat() == Qt.TextFormat.PlainText
    assert new_field(session, qtbot).error_label.textFormat() == Qt.TextFormat.PlainText
    assert show(qtbot, WorkTypeDialog(session)).error_label.textFormat() == Qt.TextFormat.PlainText
    assert show(qtbot, TypeNameDialog(session, wt.list_work_types(session.conn)[0]["id"])).error_label.textFormat() == (
        Qt.TextFormat.PlainText
    )
    assert show(qtbot, ChoicesEditor()).error_label.textFormat() == Qt.TextFormat.PlainText


def test_the_archive_confirmation_escapes_a_name_that_looks_like_html(session, qtbot, rtl_app, script):
    type_id = ensure_type(session, unique("שמות מסוכנים"))
    make_field(session, type_id, "text", "<img src=//host/x.png> & <b>x</b>")
    make_field(session, type_id, "text", "AT&T חדש")
    widget = FieldsEditor(session, type_id)
    qtbot.addWidget(widget)
    hostile, plain = widget.field_ids()
    widget.select_field(hostile)
    widget.archive_button.click()
    widget.select_field(plain)
    widget.archive_button.click()
    first, second = (text for text, _kw in script.confirm_calls)
    assert "<" not in first and "&lt;img src=//host/x.png&gt; &amp; &lt;b&gt;x&lt;/b&gt;" in first
    assert second == t("fieldsed.archive_confirm", label="AT&T חדש")  # nothing to escape: shown as typed


# ================================================================================================ options editor


@pytest.fixture
def editor(qtbot, rtl_app) -> ChoicesEditor:
    widget = ChoicesEditor()
    qtbot.addWidget(widget)
    return widget


def labels_of(editor: ChoicesEditor) -> list[str]:
    return [d.label for d in editor.drafts()]


def test_the_empty_editor_has_its_title_hint_and_disabled_buttons(editor):
    assert editor.drafts() == [] and editor.selected_token() is None
    assert not any(b.isEnabled() for b in (editor.rename_button, editor.color_button, editor.up_button,
                                           editor.down_button, editor.archive_button))  # fmt: skip
    assert editor.add_button.isEnabled() and editor.input.isEnabled()


def test_add_trims_and_appends_and_selects_the_new_option(editor):
    seen: list[None] = []
    editor.changed.connect(lambda: seen.append(None))
    assert editor.add_choice("  ראשון  ") and editor.add_choice("שני")
    assert labels_of(editor) == ["ראשון", "שני"] and len(seen) == 2
    assert editor.list.count() == 2 and editor.selected_token() == editor.drafts()[1].token


@pytest.mark.parametrize("bad", ["", "   ", "\t"])
def test_a_blank_option_is_refused_with_a_message(editor, bad):
    assert not editor.add_choice(bad)
    assert editor.error_text() == t("fielddlg.choice_blank") and editor.error_label.isVisibleTo(editor)
    assert editor.drafts() == []


def test_a_duplicate_option_is_refused_whatever_the_spelling(editor):
    editor.add_choice("הַצלחה")
    for variant in ("הַצלחה", " הצלחה ", "הצלחה"):
        assert not editor.add_choice(variant)
        assert editor.error_text() == t("error.duplicate_name")
    assert editor.add_choice("הצלחה חלקית") and editor.error_text() == ""


def test_an_over_long_option_is_refused(editor):
    assert not editor.add_choice("א" * (wt.NAME_MAX + 1))
    assert editor.error_text() == message_of("too_long", limit=wt.NAME_MAX)
    assert editor.add_choice("א" * wt.NAME_MAX)


def test_typing_in_the_new_option_box_clears_the_message(editor):
    editor.add_choice("")
    assert editor.error_label.isVisibleTo(editor) or editor.error_text()
    editor.input.setText("ק")
    assert editor.error_text() == ""


def test_rename_by_editing_the_list_item_checks_the_label(editor):
    editor.add_choice("אלף")
    editor.add_choice("בית")
    first = editor.drafts()[0].token
    item = editor.list.item(0)
    item.setText("אלף חדש")
    assert labels_of(editor) == ["אלף חדש", "בית"] and editor.error_text() == ""
    item.setText("בית")  # taken: refused, the old label comes back and the reason is shown
    assert labels_of(editor) == ["אלף חדש", "בית"] and item.text() == "אלף חדש"
    assert editor.error_text() == t("error.duplicate_name")
    item.setText("  ")
    assert item.text() == "אלף חדש" and editor.error_text() == t("fielddlg.choice_blank")
    assert editor.draft(first).label == "אלף חדש"


def test_rename_api_keeps_other_labels_and_allows_the_same_label_with_other_spelling(editor):
    editor.add_choice("מהיר")
    token = editor.drafts()[0].token
    assert editor.rename_choice(token, "  מהיר  ")  # same option: not a duplicate of itself
    assert not editor.rename_choice(999, "x")


def test_the_rename_button_starts_inline_editing(editor, qtbot):
    editor.add_choice("אחד")
    editor.show()
    qtbot.waitExposed(editor)
    editor.select_token(editor.drafts()[0].token)
    editor.rename_button.click()
    assert editor.list.state() == editor.list.State.EditingState
    editor.list.closePersistentEditor(editor.list.item(0))


def test_recolor_through_the_menu_uses_the_palette_and_can_clear(editor):
    editor.add_choice("צבעוני")
    token = editor.drafts()[0].token
    menu = editor.color_menu(token)
    names = [a.text() for a in menu.actions()]
    assert names == [t("color.none"), *(t(key) for _hex, key in PALETTE)]
    menu.actions()[3].trigger()
    assert editor.draft(token).color == PALETTE[2][0]
    menu.actions()[0].trigger()
    assert editor.draft(token).color is None


def test_the_option_list_shows_a_colour_chip_per_option(editor):
    editor.add_choice("עם צבע")
    editor.add_choice("בלי צבע")
    editor.recolor_choice(editor.drafts()[0].token, "#b42318")
    first = editor.list.item(0).icon().pixmap(14, 14).toImage()
    second = editor.list.item(1).icon().pixmap(14, 14).toImage()
    assert first.pixelColor(7, 7).name().lower() == "#b42318" and second.pixelColor(7, 7).alpha() == 0


def test_move_up_and_down_among_the_live_options_with_boundaries(editor):
    for label in ("א", "ב", "ג"):
        editor.add_choice(label)
    a, b, c = (d.token for d in editor.drafts())
    assert not editor.move_choice(a, -1) and not editor.move_choice(c, 1)
    assert editor.move_choice(a, 1) and labels_of(editor) == ["ב", "א", "ג"]
    assert editor.move_choice(c, -1) and labels_of(editor) == ["ב", "ג", "א"]
    editor.select_token(b)
    assert not editor.up_button.isEnabled() and editor.down_button.isEnabled()
    editor.down_button.click()
    assert labels_of(editor) == ["ג", "ב", "א"] and editor.selected_token() == b
    editor.select_token(a)
    assert editor.up_button.isEnabled() and not editor.down_button.isEnabled()


def test_saved_options_are_archived_dimmed_and_restorable(editor):
    spec = lambda i, label, archived=False: wt.ChoiceSpec(i, "u", f"c{i}", label, None, i, archived)  # noqa: E731
    editor.set_choices([spec(1, "פעילה"), spec(2, "ישנה", True)])
    old = editor.drafts()[1]
    assert editor.list.item(1).text() == t("metaform.archived_label", label="ישנה")
    assert editor.list.item(1).foreground().color().name().lower() == theme.current().muted.lower()
    assert not (editor.list.item(1).flags() & Qt.ItemFlag.ItemIsEditable)  # frozen
    editor.select_token(old.token)
    assert editor.archive_button.text() == t("common.restore")
    assert not editor.rename_button.isEnabled() and not editor.color_button.isEnabled()
    editor.archive_button.click()
    assert not editor.draft(old.token).archived and labels_of(editor) == ["פעילה", "ישנה"]
    editor.select_token(editor.drafts()[0].token)
    assert editor.archive_button.text() == t("common.archive")
    editor.archive_button.click()
    assert editor.drafts()[-1].label == "פעילה" and editor.drafts()[-1].archived  # archived options sort last


def test_a_new_option_is_removed_not_archived(editor):
    editor.add_choice("זמני")
    token = editor.drafts()[0].token
    editor.select_token(token)
    assert editor.archive_button.text() == t("fielddlg.choice_remove")
    assert editor.toggle_archive(token) and editor.drafts() == [] and editor.list.count() == 0
    assert not editor.toggle_archive(token)  # gone: nothing to toggle


def test_restoring_an_option_whose_label_was_taken_is_refused(editor):
    spec = lambda i, label, archived=False: wt.ChoiceSpec(i, "u", f"c{i}", label, None, i, archived)  # noqa: E731
    editor.set_choices([spec(1, "כפול", True)])
    editor.add_choice("כפול")
    old = next(d for d in editor.drafts() if d.archived)
    assert not editor.toggle_archive(old.token) and editor.error_text() == t("error.duplicate_name")
    assert editor.draft(old.token).archived


def test_an_archived_option_does_not_block_a_new_one_with_the_same_label(editor):
    spec = wt.ChoiceSpec(1, "u", "c1", "שם", None, 1, True)
    editor.set_choices([spec])
    assert editor.add_choice("שם")


def test_the_keyboard_shortcuts_act_on_the_selected_option(editor, qtbot):
    for label in ("א", "ב", "ג"):
        editor.add_choice(label)
    editor.show()
    qtbot.waitExposed(editor)
    first, second, _third = (d.token for d in editor.drafts())
    editor.select_token(second)
    fire_shortcut(editor.list, "Alt+Up")
    assert labels_of(editor) == ["ב", "א", "ג"]
    fire_shortcut(editor.list, "Alt+Down")
    assert labels_of(editor) == ["א", "ב", "ג"]
    fire_shortcut(editor.list, "Delete")
    assert editor.draft(second) is None  # a never-saved option disappears
    assert first in [d.token for d in editor.drafts()]


def test_a_read_only_editor_changes_nothing(editor):
    editor.add_choice("קיימת")
    editor.set_read_only(True)
    assert not editor.input.isEnabled() and not editor.add_button.isEnabled()
    editor.select_token(editor.drafts()[0].token)
    assert not any(b.isEnabled() for b in (editor.rename_button, editor.color_button, editor.archive_button))
    assert not (editor.list.item(0).flags() & Qt.ItemFlag.ItemIsEditable)
    editor.input.setText("חדשה")
    editor._add_from_input()
    editor._toggle_selected()
    assert labels_of(editor) == ["קיימת"]
    editor.set_read_only(False)
    assert editor.add_button.isEnabled() and editor.list.item(0).flags() & Qt.ItemFlag.ItemIsEditable


def test_set_choices_replaces_the_draft_and_clears_the_message(editor):
    editor.add_choice("")
    editor.add_choice("א")
    editor.set_choices([wt.ChoiceSpec(5, "u", "c5", "שמורה", "#175cd3", 1, False)])
    assert labels_of(editor) == ["שמורה"] and editor.error_text() == "" and editor.drafts()[0].choice_id == 5
    assert not editor.drafts()[0].is_new


def test_apply_choice_changes_runs_the_service_calls_in_a_safe_order(session):
    type_id = make_type(session)
    field_id, ids = make_choice_field(session, type_id, ("אחד", "שניים", "שלושה"), label="סדר")
    wt.archive_choice(session, ids[2])
    specs = wt.get_field(session.conn, field_id).choices
    drafts = [DraftChoice.from_spec(i, spec) for i, spec in enumerate(specs, start=1)]
    drafts[0].archived = True  # frees the label "אחד"
    drafts[2].archived = False  # restore "שלושה"
    drafts[1].label = "אחד"  # rename into the label that was just freed
    drafts.append(DraftChoice(9, "ארבעה", "#175cd3"))
    mapping = apply_choice_changes(session, field_id, drafts)
    assert set(mapping) == {1, 2, 3, 9}
    after = wt.get_field(session.conn, field_id)
    assert [(c.label, c.archived) for c in after.choices] == [("אחד", False), ("שלושה", False), ("ארבעה", False), ("אחד", True)]
    assert after.choice(mapping[9]).color == "#175cd3"


# ================================================================================================ fields table


@pytest.fixture
def table(session, qtbot, rtl_app) -> FieldsEditor:
    type_id, _people = ensure_demo_type(session)
    widget = FieldsEditor(session, type_id)
    qtbot.addWidget(widget)
    widget.resize(900, 500)
    return widget


def cell_texts(widget: FieldsEditor, field_id: int) -> list[str]:
    row = widget.view.table.row_of(field_id)
    return [widget.view.table.item(row, c).text() for c in range(widget.view.table.columnCount())]


def spec_id(widget: FieldsEditor, key: str) -> int:
    return next(s.id for s in wt.describe_fields(widget.session.conn, widget.work_type_id, True) if s.key == key)


def test_the_table_lists_the_live_fields_in_field_order_with_their_details(table):
    live = wt.describe_fields(table.session.conn, table.work_type_id)
    assert table.field_ids() == [s.id for s in live] and len(live) == 10
    headers = [table.view.table.horizontalHeaderItem(c).text() for c in range(table.view.table.columnCount())]
    assert headers == [t(f"fieldsed.col_{name}") for name in ("label", "type", "unit", "required", "choices", "status")]
    runs = cell_texts(table, spec_id(table, "runs"))
    assert runs[:2] == ["מספר חזרות", t("worktype.fieldtype.number")] and runs[2] == ltr("פעמים")
    assert runs[3] == "" and runs[5] == t("fieldsed.status_live")
    assert cell_texts(table, spec_id(table, "exp_id"))[3] == t("fieldsed.required_yes")
    equipment = cell_texts(table, spec_id(table, "equipment"))
    assert equipment[4] == "3"  # the archived option is not counted
    assert cell_texts(table, spec_id(table, "outcome"))[4] == "3" and cell_texts(table, spec_id(table, "runs"))[4] == ""


def test_archived_fields_are_hidden_until_the_toggle_and_then_dimmed_and_last(table):
    legacy = spec_id(table, "legacy_serial")
    assert legacy not in table.field_ids()
    table.archived_box.setChecked(True)
    assert table.field_ids()[-1] == legacy and len(table.field_ids()) == 11
    texts = cell_texts(table, legacy)
    assert texts[5] == t("fieldsed.status_archived")
    row = table.view.table.row_of(legacy)
    assert table.view.table.item(row, 0).foreground().color().name().lower() == theme.current().muted.lower()
    table.archived_box.setChecked(False)
    assert legacy not in table.field_ids()


def test_selecting_a_row_enables_the_right_buttons(table):
    assert table.current_field_id() is None
    assert table.add_button.isEnabled() and not table.edit_button.isEnabled()
    assert not table.archive_button.isEnabled() and not table.up_button.isEnabled()
    ids = table.field_ids()
    table.select_field(ids[0])
    assert table.edit_button.isEnabled() and table.archive_button.isEnabled()
    assert not table.up_button.isEnabled() and table.down_button.isEnabled()
    table.select_field(ids[-1])
    assert table.up_button.isEnabled() and not table.down_button.isEnabled()
    table.select_field(ids[3])
    assert table.up_button.isEnabled() and table.down_button.isEnabled()


def test_the_current_field_signal_follows_the_selection(table):
    seen: list = []
    table.current_field_changed.connect(seen.append)
    table.select_field(table.field_ids()[2])
    assert seen[-1] == table.field_ids()[2]


def test_move_up_and_down_use_the_service_and_keep_the_selection(table, script):
    ids = table.field_ids()
    emitted: list[None] = []
    table.changed.connect(lambda: emitted.append(None))
    table.select_field(ids[1])
    table.down_button.click()
    expected = [ids[0], ids[2], ids[1], *ids[3:]]
    assert table.field_ids() == expected and table.current_field_id() == ids[1]
    assert [s.id for s in wt.describe_fields(table.session.conn, table.work_type_id)] == expected
    table.up_button.click()
    table.up_button.click()
    assert table.field_ids() == [ids[1], ids[0], *ids[2:]] and table.current_field_id() == ids[1]
    assert len(emitted) == 3 and not script.errors
    table.up_button.click()  # at the top: nothing happens
    assert len(emitted) == 3


def test_the_keyboard_moves_and_archives_the_selected_field(table, qtbot, script):
    table.show()
    qtbot.waitExposed(table)
    ids = table.field_ids()
    table.select_field(ids[2])
    fire_shortcut(table.view.table, "Alt+Up")
    assert table.field_ids()[1] == ids[2]
    fire_shortcut(table.view.table, "Alt+Down")
    assert table.field_ids() == ids
    script.confirms = [True]
    fire_shortcut(table.view.table, "Delete")
    assert len(script.confirm_calls) == 1 and ids[2] not in table.field_ids()


def test_archive_asks_first_and_cancel_changes_nothing(table, script):
    field = spec_id(table, "exp_id")
    table.select_field(field)
    script.confirms = [False]
    table.archive_button.click()
    assert len(script.confirm_calls) == 1 and field in table.field_ids()
    text, kwargs = script.confirm_calls[0]
    assert text == t("fieldsed.archive_confirm", label="מזהה ניסוי") and kwargs["title"] == t("fieldsed.archive_title")
    assert not wt.get_field(table.session.conn, field).archived
    script.confirms = [True]
    emitted: list[None] = []
    table.changed.connect(lambda: emitted.append(None))
    table.archive_button.click()
    assert wt.get_field(table.session.conn, field).archived and field not in table.field_ids() and emitted == [None]
    assert table.current_field_id() is None  # a hidden row cannot stay selected


def test_archive_then_restore_through_the_toggle_puts_the_field_last(table, script):
    field = spec_id(table, "legacy_serial")
    table.archived_box.setChecked(True)
    table.select_field(field)
    assert table.restore_button.isVisibleTo(table) and not table.archive_button.isVisibleTo(table)
    assert table.restore_button.isEnabled()
    table.restore_button.click()
    live = wt.describe_fields(table.session.conn, table.work_type_id)
    assert live[-1].id == field and not live[-1].archived and not script.errors
    assert table.archive_button.isVisibleTo(table) and not table.restore_button.isVisibleTo(table)
    assert cell_texts(table, field)[5] == t("fieldsed.status_live")


def test_restore_refused_when_a_live_field_took_the_label(table, script):
    field = spec_id(table, "legacy_serial")
    make_field(table.session, table.work_type_id, "text", "מספר סידורי ישן")
    table.archived_box.setChecked(True)
    table.select_field(field)
    table.restore_button.click()
    assert script.errors == [message_of("duplicate_name")]
    assert wt.get_field(table.session.conn, field).archived and table.current_field_id() == field


def test_add_opens_the_dialog_and_selects_and_announces_the_new_field(table, script):
    emitted: list[None] = []
    table.changed.connect(lambda: emitted.append(None))

    def create(dialog):
        assert dialog.is_new and dialog.work_type_id == table.work_type_id
        dialog.label_edit.setText("שדה חדש מהטבלה")
        dialog.type_combo.set_value("bool")
        dialog.accept()

    script.action = create
    table.add_button.click()
    assert table.field_ids()[-1] == table.current_field_id() and cell_texts(table, table.current_field_id())[0] == "שדה חדש מהטבלה"
    assert emitted == [None] and len(table.field_ids()) == 11


def test_a_cancelled_add_changes_nothing_and_announces_nothing(table, script):
    emitted: list[None] = []
    table.changed.connect(lambda: emitted.append(None))
    script.action = lambda dialog: dialog.reject()
    table.add_button.click()
    assert emitted == [] and len(table.field_ids()) == 10


def test_edit_opens_the_selected_field_by_button_double_click_and_enter(table, script, qtbot):
    field = spec_id(table, "runs")
    table.show()
    qtbot.waitExposed(table)
    table.select_field(field)
    script.action = lambda dialog: dialog.reject()
    table.edit_button.click()
    view = table.view.table
    point = view.visualItemRect(view.item(view.row_of(field), 0)).center()
    double_click(view.viewport(), point)
    view.setFocus()
    qtbot.keyClick(view, Qt.Key.Key_Return)
    assert len(script.opened) == 3
    assert [d.windowTitle() for d in script.opened] == [t("fielddlg.title_edit")] * 3
    assert [d.label_edit.text() for d in script.opened] == ["מספר חזרות"] * 3


def test_an_edit_that_renames_a_field_refreshes_the_table(table, script):
    field = spec_id(table, "calibrated")
    table.select_field(field)

    def rename(dialog):
        dialog.label_edit.setText("כיול הושלם")
        dialog.accept()

    script.action = rename
    table.edit_button.click()
    assert cell_texts(table, field)[0] == "כיול הושלם" and table.current_field_id() == field


def test_archiving_a_field_that_was_archived_elsewhere_is_harmless(table, script):
    field = spec_id(table, "exp_id")
    table.select_field(field)
    wt.archive_field(table.session, field)  # another window did it; this table is stale
    script.confirms = [True]
    table.archive_button.click()
    assert len(script.confirm_calls) == 1 and script.errors == []
    assert field not in table.field_ids() and wt.get_field(table.session.conn, field).archived


def test_moving_with_a_stale_list_shows_the_refusal_and_catches_up(table, script):
    ids = table.field_ids()
    table.select_field(ids[1])
    wt.archive_field(table.session, ids[4])  # another window changed the live set; this table is stale
    table.down_button.click()
    assert script.errors == [message_of("worktype_reorder_mismatch")]
    assert ids[4] not in table.field_ids() and table.current_field_id() == ids[1]
    table.down_button.click()  # the table is current again: the move works
    assert script.errors == [message_of("worktype_reorder_mismatch")]
    assert table.field_ids()[2] == ids[1]


def test_the_context_menu_matches_the_selection_state(table):
    empty = table.context_entries(None)
    assert [e[0] for e in empty] == [t("fieldsed.add")] and empty[0][2] is True
    ids = table.field_ids()
    entries = table.context_entries(ids[0])
    labels = [e[0] for e in entries if e is not None]
    assert labels == [t("fieldsed.add"), t("common.edit"), t("common.archive"), t("fieldsed.move_up"), t("fieldsed.move_down")]
    flags = {e[0]: e[2] for e in entries if e is not None}
    assert flags[t("fieldsed.move_up")] is False and flags[t("fieldsed.move_down")] is True
    assert entries.count(None) == 2
    last = {e[0]: e[2] for e in table.context_entries(ids[-1]) if e is not None}
    assert last[t("fieldsed.move_up")] is True and last[t("fieldsed.move_down")] is False
    table.archived_box.setChecked(True)
    archived = [e[0] for e in table.context_entries(spec_id(table, "legacy_serial")) if e is not None]
    assert t("common.restore") in archived and t("common.archive") not in archived


def test_a_context_menu_action_runs_the_same_code_as_the_button(table, script):
    ids = table.field_ids()
    table.select_field(ids[1])
    entries = {e[0]: e for e in table.context_entries(ids[1]) if e is not None}
    entries[t("fieldsed.move_down")][1]()
    assert table.field_ids()[2] == ids[1]


def test_right_clicking_a_row_selects_it_and_builds_its_menu(table, qtbot, monkeypatch):
    opened: list = []
    monkeypatch.setattr("researchmanager.ui.widgets.fields_table.build_menu",
                        lambda parent, entries: opened.append(entries) or type("M", (), {"exec": lambda self, pos: None})())  # fmt: skip
    ids = table.field_ids()
    table.show()
    qtbot.waitExposed(table)
    target = table.view.table.item(table.view.table.row_of(ids[4]), 0)
    point = table.view.table.visualItemRect(target).center()
    table.view.table.customContextMenuRequested.emit(point)
    assert table.current_field_id() == ids[4] and opened and opened[0][0][0] == t("fieldsed.add")
    assert isinstance(point, QPoint)


def test_a_type_without_fields_shows_the_empty_state_with_an_add_action(session, qtbot, rtl_app, script):
    type_id = ensure_type(session, unique("סוג בלי שדות"))
    widget = FieldsEditor(session, type_id)
    qtbot.addWidget(widget)
    assert widget.view.showing_placeholder() and not widget.view.showing_no_results()
    assert widget.view.empty.title_label.text() == t("fieldsed.empty_title")
    assert widget.view.empty.action_button.text() == t("fieldsed.add") and widget.view.empty.action_button.isEnabled()
    script.action = lambda dialog: (dialog.label_edit.setText("ראשון"), dialog.accept())
    widget.view.empty.action_button.click()
    assert not widget.view.showing_placeholder() and widget.field_ids() == [widget.current_field_id()]


def test_no_type_selected_shows_a_hint_and_disables_everything(session, qtbot, rtl_app):
    widget = FieldsEditor(session, None)
    qtbot.addWidget(widget)
    assert widget.no_type.title_label.text() == t("fieldsed.no_type_title")
    assert widget._stack.currentWidget() is widget.no_type
    assert not any(b.isEnabled() for b in (widget.add_button, widget.edit_button, widget.archive_button))
    assert not widget.archived_box.isEnabled() and not widget.editable
    widget.add_field()
    widget.archive_selected()
    widget.move_selected(1)


def test_switching_the_type_reloads_the_table(session, qtbot, rtl_app):
    demo, _people = ensure_demo_type(session)
    other = ensure_type(session, unique("אחר"))
    make_field(session, other, "text", "שדה יחיד")
    widget = FieldsEditor(session, demo)
    qtbot.addWidget(widget)
    assert len(widget.field_ids()) == 10
    widget.set_work_type(other)
    assert live_labels(session, other) == ["שדה יחיד"] and len(widget.field_ids()) == 1
    widget.set_work_type(None)
    assert widget._stack.currentWidget() is widget.no_type and widget.field_ids() == []


def test_a_type_that_disappears_falls_back_to_the_no_type_state(session, qtbot, rtl_app):
    type_id = ensure_type(session, unique("יעלם"))
    widget = FieldsEditor(session, type_id)
    qtbot.addWidget(widget)
    widget.work_type_id = 999_999
    widget.refresh()
    assert widget.work_type_id is None and widget._stack.currentWidget() is widget.no_type


def test_a_read_only_session_can_look_but_not_change(ro_session, qtbot, rtl_app, script):
    type_id = next(row["id"] for row in wt.list_work_types(ro_session.conn) if wt.describe_fields(ro_session.conn, row["id"]))
    widget = FieldsEditor(ro_session, type_id)
    qtbot.addWidget(widget)
    ids = widget.field_ids()
    assert ids and not widget.editable
    widget.select_field(ids[0])
    assert not any(b.isEnabled() for b in (widget.add_button, widget.archive_button, widget.up_button, widget.down_button))
    assert widget.edit_button.isEnabled() and widget.edit_button.text() == t("fieldsed.view")
    assert widget.note_label.isVisibleTo(widget)
    assert widget.note_label.text() == t("widgets.read_only_tooltip")
    assert widget.add_button.toolTip() == t("widgets.read_only_tooltip")
    flags = {e[0]: e[2] for e in widget.context_entries(ids[0]) if e is not None}
    assert flags[t("fieldsed.add")] is False and flags[t("common.archive")] is False and flags[t("fieldsed.view")] is True
    widget.add_field()
    widget.archive_selected()
    widget.move_selected(1)
    assert script.confirm_calls == [] and script.opened == []
    script.action = lambda dialog: None
    widget.edit_button.click()
    assert script.opened and script.opened[0].read_only and wt.describe_fields(ro_session.conn, type_id)[0].id == ids[0]


def test_an_archived_type_cannot_have_its_fields_changed(session, qtbot, rtl_app, script):
    type_id, _people = ensure_demo_type(session)
    copy = wt.duplicate_work_type(session, type_id, name=unique("עותק לארכיון"))
    wt.archive_work_type(session, copy)
    widget = FieldsEditor(session, copy)
    qtbot.addWidget(widget)
    widget.select_field(widget.field_ids()[0])
    assert not widget.editable and not widget.add_button.isEnabled() and not widget.archive_button.isEnabled()
    assert widget.note_label.text() == t("fieldsed.type_archived")
    assert widget.view.table.rowCount() > 0


def test_restoring_the_type_makes_the_table_editable_again(session, qtbot, rtl_app):
    type_id = ensure_type(session, unique("לארכיון ובחזרה"))
    make_field(session, type_id, "text", "שדה")
    widget = FieldsEditor(session, type_id)
    qtbot.addWidget(widget)
    wt.archive_work_type(session, type_id)
    widget.refresh()
    assert not widget.editable
    wt.restore_work_type(session, type_id)
    widget.refresh()
    assert widget.editable and widget.add_button.isEnabled() and widget.note_label.text() == ""


def test_the_selection_survives_a_refresh_and_follows_the_id(table):
    ids = table.field_ids()
    table.select_field(ids[5])
    make_field(table.session, table.work_type_id, "text", "שדה שנוסף מבחוץ")
    table.refresh()
    assert table.current_field_id() == ids[5] and len(table.field_ids()) == 11
    wt.reorder_fields(table.session, table.work_type_id, list(reversed(table.field_ids())))
    table.refresh()
    assert table.current_field_id() == ids[5] and table.field_ids()[-1] == [s.id for s in wt.describe_fields(
        table.session.conn, table.work_type_id)][-1]  # fmt: skip


def test_a_service_failure_is_shown_and_the_table_refreshes(table, script, monkeypatch):
    ids = table.field_ids()
    table.select_field(ids[1])

    def refuse(*args, **kwargs):
        raise ValidationError("worktype_reorder_mismatch")

    monkeypatch.setattr(wt, "reorder_fields", refuse)
    emitted: list[None] = []
    table.changed.connect(lambda: emitted.append(None))
    table.down_button.click()
    assert script.errors == [message_of("worktype_reorder_mismatch")] and emitted == []
    assert table.field_ids() == ids and table.current_field_id() == ids[1]


def test_the_table_is_not_sortable_by_header_clicks(table):
    header = table.view.table.horizontalHeader()
    assert not header.sectionsClickable() and not header.isSortIndicatorShown() and header.sortIndicatorSection() == -1
    before = table.field_ids()
    header.sectionClicked.emit(0)
    assert table.field_ids() == before


def test_labels_in_the_table_are_not_interpreted_as_rich_text(session, qtbot, rtl_app):
    type_id = ensure_type(session, unique("טקסט מיוחד"))
    make_field(session, type_id, "text", "<b>מודגש</b> & נוסף")
    widget = FieldsEditor(session, type_id)
    qtbot.addWidget(widget)
    assert cell_texts(widget, widget.field_ids()[0])[0] == "<b>מודגש</b> & נוסף"


# ================================================================================================ builder assembly


def test_a_preview_form_follows_the_fields_editor(session, qtbot, rtl_app, script):
    """What the type builder page does: reload the generated form whenever the fields editor says it changed."""
    from researchmanager.ui.widgets.metadata_form import MetadataForm, load_form_specs, people_provider

    type_id = ensure_type(session, unique("סוג עם תצוגה מקדימה"))
    editor = FieldsEditor(session, type_id)
    preview = MetadataForm(people=people_provider(session.conn))
    qtbot.addWidget(editor)
    qtbot.addWidget(preview)
    editor.changed.connect(lambda: preview.set_fields(load_form_specs(session.conn, type_id)))

    def add(label: str, kind: str, **extra):
        def action(dialog):
            dialog.label_edit.setText(label)
            dialog.type_combo.set_value(kind)
            dialog.required_box.setChecked(extra.get("required", False))
            dialog.accept()

        script.action = action
        editor.add_button.click()

    add("כמות", "number", required=True)
    add("הערות", "longtext")
    assert [spec.label for spec in preview.fields()] == ["כמות", "הערות"]
    assert preview.row_label(preview.keys()[0]).text() == t("form.required_label", label="כמות")
    editor.select_field(editor.field_ids()[1])
    editor.up_button.click()
    assert [spec.label for spec in preview.fields()] == ["הערות", "כמות"]
    editor.select_field(editor.field_ids()[0])
    script.confirms = [True]
    editor.archive_button.click()
    assert [spec.label for spec in preview.fields()] == ["כמות"]
    assert preview.validate() == [(preview.keys()[0], t("metaform.err_required", field="כמות"))]


# ================================================================================================ layout


@pytest.fixture
def screen_env(controller, make_workspace):
    import screens

    env = screens.ScreenEnv(controller=controller, workspace=make_workspace("מחלקת מחקר — ניסויים"), sessions=[])
    yield env
    for opened in env.sessions:
        opened.close()


def _factories():
    import screens

    names = ("WorkTypeDialog", "TypeNameDialog", "FieldDialog", "ChoicesEditor", "FieldsEditor", "MetadataForm")
    return [(name, index, factory) for name in names for index, factory in enumerate(screens.SCREENS[name])]


def test_the_overlap_check_sees_overlaps_and_ignores_neighbours(qtbot, rtl_app):
    from PySide6.QtWidgets import QWidget

    host = QWidget()
    qtbot.addWidget(host)
    first, second = QLabel("א", host), QLabel("ב", host)
    first.setGeometry(0, 0, 100, 40)
    second.setGeometry(0, 39, 100, 40)  # one pixel row shared
    host.resize(200, 100)
    host.show()
    assert len(overlapping_children(host)) == 1
    second.setGeometry(0, 40, 100, 40)  # touching, not overlapping
    assert overlapping_children(host) == []


@pytest.mark.parametrize(("name", "index", "factory"), _factories(), ids=lambda v: str(v) if isinstance(v, (str, int)) else "")
def test_no_row_is_painted_over_another_at_any_supported_size(screen_env, rtl_app, name, index, factory):
    """The editors keep fixed-height inputs and their messages apart, from the page minimum up to a wide window."""
    import screens

    for size in (screens.MIN_SIZE.get(name), "minimum", (1100, 700), (1366, 700)):
        widget = factory(screen_env)
        if size == "minimum":  # what the layout itself reports as the smallest size: it must really be enough
            widget.resize(widget.minimumSizeHint().expandedTo(widget.minimumSize()))
        elif size is not None:
            widget.resize(*size)
        widget.show()
        rtl_app.processEvents()
        try:
            assert overlapping_children(widget) == [], f"{name}-{index} at {size}"
        finally:
            widget.close()
            widget.deleteLater()
            for opened in screen_env.sessions:
                opened.close()
            screen_env.sessions.clear()


# ================================================================================================ option labels on save


def _drafts_of(session, field_id: int) -> list[DraftChoice]:
    specs = wt.get_field(session.conn, field_id).choices
    return [DraftChoice.from_spec(token, spec) for token, spec in enumerate(specs, start=1)]


def _apply(session, field_id: int, drafts) -> dict[int, int]:
    with tx(session.conn):
        return apply_choice_changes(session, field_id, drafts)


def _live(session, field_id: int) -> list[str]:
    return [c.label for c in wt.get_field(session.conn, field_id).choices if not c.archived]


def _renamed_labels(session, field_id: int) -> list[str]:
    """Every label a ``choice_renamed`` audit row wrote for the options of the field (oldest first)."""
    ids = {c.id for c in wt.get_field(session.conn, field_id).choices}
    rows = [r for r in audit_rows(session.conn, "field_choice", operation="choice_renamed") if r["entity_id"] in ids]
    return [changes_of(r)["label"][1] for r in rows]


def test_a_shift_of_labels_needs_no_temporary_label(session):
    """"רמה 1/2/3" becoming "רמה 2/3/4": every step has a free label if the last option moves first."""
    field_id, _ids = make_choice_field(session, make_type(session), ("רמה 1", "רמה 2", "רמה 3"), label="דרגה")
    drafts = _drafts_of(session, field_id)
    for draft, label in zip(drafts, ("רמה 2", "רמה 3", "רמה 4"), strict=True):
        draft.label = label
    _apply(session, field_id, drafts)
    assert _live(session, field_id) == ["רמה 2", "רמה 3", "רמה 4"]
    assert _renamed_labels(session, field_id) == ["רמה 4", "רמה 3", "רמה 2"]  # nothing was parked


def test_a_swap_parks_one_option_under_a_label_that_never_stays(session):
    field_id, _ids = make_choice_field(session, make_type(session), ("כן", "לא"), label="תשובה")
    drafts = _drafts_of(session, field_id)
    drafts[0].label, drafts[1].label = "לא", "כן"
    _apply(session, field_id, drafts)
    assert _live(session, field_id) == ["לא", "כן"]
    parked = [label for label in _renamed_labels(session, field_id) if label.startswith("~")]
    assert len(parked) == 1  # the only step that shows a temporary label
    assert not any(c.label.startswith("~") for c in wt.get_field(session.conn, field_id).choices)


@pytest.mark.parametrize("size", [2, 3, 4, 6])
def test_a_rotation_of_labels_is_applied(session, size):
    labels = [f"אפשרות {i}" for i in range(size)]
    field_id, ids = make_choice_field(session, make_type(session), labels, label="סיבוב")
    drafts = _drafts_of(session, field_id)
    for draft, label in zip(drafts, labels[1:] + labels[:1], strict=True):
        draft.label = label
    _apply(session, field_id, drafts)
    assert _live(session, field_id) == labels[1:] + labels[:1]
    assert [c.id for c in wt.get_field(session.conn, field_id).choices] == ids  # same options, new names


@pytest.mark.parametrize("seed", range(12))
def test_any_permutation_of_option_labels_is_applied(session, seed):
    rnd = random.Random(seed)
    labels = [f"שם {i}" for i in range(rnd.randint(2, 7))]
    field_id, _ids = make_choice_field(session, make_type(session), labels, label="פרמוטציה")
    drafts = _drafts_of(session, field_id)
    wanted = labels[:]
    rnd.shuffle(wanted)
    for draft, label in zip(drafts, wanted, strict=True):
        draft.label = label
    if rnd.random() < 0.5:  # a brand new option next to the permutation
        drafts.append(DraftChoice(99, "שם חדש", None))
        wanted.append("שם חדש")
    _apply(session, field_id, drafts)
    assert _live(session, field_id) == wanted
    assert not any(label.startswith("~") for label in _live(session, field_id))


def test_restoring_and_renaming_the_same_option_in_one_save(session):
    field_id, ids = make_choice_field(session, make_type(session), ("A1", "A2"), label="צמד")
    wt.archive_choice(session, ids[0])
    drafts = _drafts_of(session, field_id)
    old = next(d for d in drafts if d.archived)
    live = next(d for d in drafts if not d.archived)
    old.archived = False
    old.label = "A2"  # restored under its own label "A1", then renamed to the label the live option gives up
    live.label = "A3"
    _apply(session, field_id, drafts)
    assert sorted(_live(session, field_id)) == ["A2", "A3"]
    assert wt.get_field(session.conn, field_id).choice(ids[0]).label == "A2"


def test_a_label_taken_behind_the_dialogs_back_is_refused_not_looped_on(session):
    """Another window added the label while the dialog was open: the service says so, nothing is half written."""
    field_id, _ids = make_choice_field(session, make_type(session), ("אחד", "שניים"), label="שדה")
    drafts = _drafts_of(session, field_id)
    drafts[0].label = "שלוש"
    wt.add_choice(session, field_id, "שלוש")  # the other window
    with pytest.raises(ValidationError) as info, tx(session.conn):
        apply_choice_changes(session, field_id, drafts)
        pytest.fail("the conflicting rename went through")
    assert info.value.code == "duplicate_name"
    assert _live(session, field_id) == ["אחד", "שניים", "שלוש"]


def test_a_chain_that_ends_at_a_label_taken_from_outside_is_refused_not_looped_on(session):
    """The first option waits for the second, the second for a label the third option took behind the back."""
    field_id, ids = make_choice_field(session, make_type(session), ("א", "ב", "ג"), label="שדה")
    drafts = _drafts_of(session, field_id)
    drafts[0].label, drafts[1].label = "ב", "ד"
    wt.rename_choice(session, ids[2], "ד")  # the other window
    with pytest.raises(ValidationError) as info, tx(session.conn):
        apply_choice_changes(session, field_id, drafts)
    assert info.value.code == "duplicate_name"
    assert _live(session, field_id) == ["א", "ב", "ד"]  # rolled back as a whole


def test_the_field_dialog_saves_a_label_swap_from_the_options_editor(session, qtbot, rtl_app):
    type_id = make_type(session)
    field_id, _ids = make_choice_field(session, type_id, ("ראשון", "שני"), label="סדר")
    dialog = show(qtbot, FieldDialog(session, type_id, field_id=field_id))
    first, second = (d.token for d in dialog.choices_editor.drafts())
    assert dialog.choices_editor.rename_choice(first, "זמני")
    assert dialog.choices_editor.rename_choice(second, "ראשון")
    assert dialog.choices_editor.rename_choice(first, "שני")
    dialog.accept()
    assert dialog.result() == QDialog.DialogCode.Accepted and inline_error(dialog) == ""
    assert _live(session, field_id) == ["שני", "ראשון"]


# ================================================================================================ keyboard, names, size


def spec_id_of(session, type_id: int, key: str) -> int:
    return next(s.id for s in wt.describe_fields(session.conn, type_id, True) if s.key == key)


def _press_tab(*, back: bool = False):
    target = QApplication.focusWidget()
    assert target is not None, "nothing has the keyboard focus"
    key = Qt.Key.Key_Backtab if back else Qt.Key.Key_Tab
    mods = Qt.KeyboardModifier.ShiftModifier if back else Qt.KeyboardModifier.NoModifier
    for kind in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
        QApplication.sendEvent(target, QKeyEvent(kind, key, mods))
    QApplication.processEvents()
    return QApplication.focusWidget()


def _activate(qtbot, window) -> None:
    window.show()
    window.activateWindow()
    qtbot.waitUntil(window.isActiveWindow, timeout=3000)
    qtbot.wait(20)


def _tab_ring(first, limit: int = 80) -> list:
    """Press Tab from ``first`` until the focus is back on it; the widgets visited, ``first`` included."""
    ring = [first]
    for _ in range(limit):
        now = _press_tab()
        if now is first:
            return ring
        ring.append(now)
    raise AssertionError(f"Tab does not come back to the start after {limit} presses: {[type(w).__name__ for w in ring]}")


@pytest.mark.parametrize("which", ["work_type_new", "work_type_edit", "field_text", "field_number", "field_multichoice"])
def test_the_keyboard_walks_through_a_dialog_and_ends_on_save_and_cancel(session, qtbot, rtl_app, which):
    """Opening, then Tab only: every input in turn, then "שמירה", then "ביטול", then back to the first input."""
    type_id, _people = ensure_demo_type(session)
    dialog = {
        "work_type_new": lambda: WorkTypeDialog(session),
        "work_type_edit": lambda: WorkTypeDialog(session, work_type_id=type_id),
        "field_text": lambda: FieldDialog(session, type_id),
        "field_number": lambda: FieldDialog(session, type_id, field_id=spec_id_of(session, type_id, "temperature")),
        "field_multichoice": lambda: FieldDialog(session, type_id, field_id=spec_id_of(session, type_id, "equipment")),
    }[which]()
    show(qtbot, dialog)
    dialog.resize(760, 1300)
    _activate(qtbot, dialog)
    first = dialog.name_edit if hasattr(dialog, "name_edit") else dialog.label_edit
    assert QApplication.focusWidget() is first
    ring = _tab_ring(first)
    cancel = dialog.buttons.buttons()[1]
    assert ring.index(dialog.save_button) == len(ring) - 2 and ring[-1] is cancel  # Save, Cancel, then the start again
    assert len(ring) == len({id(w) for w in ring})  # no stop twice: nothing traps or cycles the Tab key


def test_the_duplicate_dialog_opens_on_its_name_with_the_suggestion_selected(session, qtbot, rtl_app):
    type_id, _people = ensure_demo_type(session)
    dialog = show(qtbot, TypeNameDialog(session, type_id))
    _activate(qtbot, dialog)
    assert QApplication.focusWidget() is dialog.name_edit
    assert dialog.name_edit.selectedText() == dialog.name_edit.text() == t("worktype.copy_name", name=DEMO_TYPE_NAME)


def test_every_input_has_a_name_that_tells_it_from_the_others(session, qtbot, rtl_app):
    """The accessible names of the field dialog's inputs are the row labels: unique, none empty."""
    from PySide6.QtGui import QAccessible

    dialog = show(qtbot, FieldDialog(session, ensure_demo_type(session)[0]))
    dialog.type_combo.set_value("number")
    dialog.show()
    qtbot.wait(20)
    named = {
        "label": dialog.label_edit, "key": dialog.key_edit, "help": dialog.help_edit, "unit": dialog.unit_edit,
        "min": dialog.min_number.edit, "max": dialog.max_number.edit, "type": dialog.type_combo,
        "default": dialog.default_editor("number").focus_widget(),
    }  # fmt: skip
    names = {key: QAccessible.queryAccessibleInterface(w).text(QAccessible.Text.Name) for key, w in named.items()}
    assert all(names.values()) and len(set(names.values())) == len(names), names
    assert names["label"] == t("fielddlg.label") and names["min"] == t("fielddlg.number_min")


def test_the_progress_mode_combo_is_named_by_its_row(session, qtbot, rtl_app):
    dialog = show(qtbot, WorkTypeDialog(session))
    assert dialog.mode_combo.accessibleName() == t("wtdlg.progress")
    assert dialog.category_combo.accessibleName() == t("wtdlg.category")
    assert dialog.description_edit.accessibleName() == t("common.description")


def test_the_check_boxes_of_the_dialogs_are_tall_enough_to_hit(session, qtbot, rtl_app):
    type_dialog = show(qtbot, WorkTypeDialog(session))
    field_dialog = show(qtbot, FieldDialog(session, ensure_demo_type(session)[0]))
    editor = show(qtbot, FieldsEditor(session, ensure_demo_type(session)[0]))
    boxes = [*type_dialog.applies_boxes.values(), field_dialog.required_box, editor.archived_box]
    assert all(box.minimumHeight() >= 28 for box in boxes)


class _Screen:
    def __init__(self, height: int) -> None:
        self._height = height

    def availableGeometry(self) -> QRect:  # noqa: N802 - Qt API name
        return QRect(0, 0, 1366, self._height)


@pytest.mark.parametrize("height", [700, 1040])
def test_a_dialog_is_never_taller_than_the_screen_allows(session, qtbot, rtl_app, monkeypatch, height):
    monkeypatch.setattr(QGuiApplication, "primaryScreen", staticmethod(lambda: _Screen(height)))
    type_id, _people = ensure_demo_type(session)
    for dialog in (WorkTypeDialog(session, work_type_id=type_id), FieldDialog(session, type_id)):
        show(qtbot, dialog)
        assert dialog.height() <= height - dialog_layout.SCREEN_MARGIN


def test_a_short_dialog_is_not_stretched_to_the_screen(session, qtbot, rtl_app, monkeypatch):
    """A dialog whose content fits is as tall as the content, not as tall as the screen."""
    monkeypatch.setattr(QGuiApplication, "primaryScreen", staticmethod(lambda: _Screen(2000)))
    dialog = show(qtbot, FieldDialog(session, ensure_demo_type(session)[0]))
    dialog.show()
    qtbot.wait(30)
    scroll = dialog.findChild(QScrollArea)
    assert scroll.verticalScrollBar().maximum() == 0  # nothing hidden below ...
    assert dialog.height() < 900  # ... and not a screen full of empty space either


def test_the_scroll_bar_gap_is_on_the_side_of_the_bar(rtl_app):
    left, _top, right, _bottom = scrollbar_margins()  # the app is right-to-left: the bar is on the left
    assert (left, right) == (SCROLLBAR_GAP, 0)
    QGuiApplication.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
    try:
        left, _top, right, _bottom = scrollbar_margins()
        assert (left, right) == (0, SCROLLBAR_GAP)
    finally:
        QGuiApplication.setLayoutDirection(Qt.LayoutDirection.RightToLeft)


def test_the_dialog_body_scroll_area_is_not_a_tab_stop(session, qtbot, rtl_app):
    dialog = show(qtbot, WorkTypeDialog(session))
    scroll = dialog.findChild(QScrollArea)
    assert scroll.focusPolicy() == Qt.FocusPolicy.NoFocus


# ================================================================================================ pickers and the suggested name


def _icon_button(dialog: WorkTypeDialog, name: str) -> QToolButton:
    found = [b for b in dialog.icon_picker.findChildren(QToolButton) if b.accessibleName() == name]
    assert len(found) == 1
    return found[0]


def test_a_stored_icon_the_picker_does_not_offer_is_explained_kept_and_can_be_replaced(session, qtbot, rtl_app):
    type_id = make_type(session, icon="timeline")
    dialog = show(qtbot, WorkTypeDialog(session, work_type_id=type_id))
    assert dialog.icon_note.isVisibleTo(dialog) and dialog.icon_note.text() == t("wtdlg.icon_kept")
    assert not dialog.is_dirty()
    _icon_button(dialog, t("icon.flask")).click()
    assert dialog.is_dirty() and not dialog.icon_note.isVisibleTo(dialog)
    dialog.accept()
    assert wt.get_work_type(session.conn, type_id)["icon"] == "flask"


def test_a_type_without_an_icon_or_with_an_offered_one_shows_no_icon_note(session, qtbot, rtl_app):
    plain = show(qtbot, WorkTypeDialog(session))
    offered = show(qtbot, WorkTypeDialog(session, work_type_id=make_type(session, icon="bell")))
    assert not plain.icon_note.isVisibleTo(plain) and not offered.icon_note.isVisibleTo(offered)
    _icon_button(plain, t("icon.none")).click()  # nothing to clear: no change, no question when closing
    assert not plain.is_dirty()


def test_the_picker_buttons_show_their_keyboard_focus(session, qtbot, rtl_app):
    dialog = show(qtbot, WorkTypeDialog(session, work_type_id=ensure_demo_type(session)[0]))
    assert "QToolButton:checked:focus" in dialog.icon_picker.styleSheet()
    chips = dialog.color_picker.findChildren(QToolButton)
    assert chips and all("QToolButton:focus" in chip.styleSheet() for chip in chips)
    assert theme.current().text in chips[1].styleSheet()  # the ring is the text colour: visible on both themes


def test_the_suggested_copy_name_is_numbered_when_taken_and_never_too_long(session, qtbot, rtl_app):
    source = make_type(session, "מקור לשכפול")
    seen = []
    for _ in range(3):
        dialog = show(qtbot, TypeNameDialog(session, source))
        seen.append(dialog.name_edit.text())
        dialog.accept()
        assert inline_error(dialog) == "" and dialog.saved_id is not None
    assert seen == [t("worktype.copy_name", name="מקור לשכפול"), t("worktype.copy_name_n", name="מקור לשכפול", n=2),
                    t("worktype.copy_name_n", name="מקור לשכפול", n=3)]  # fmt: skip
    longest = wt.create_work_type(session, "ר" * wt.NAME_MAX)
    for _ in range(2):  # the limit holds for the first copy and for the numbered ones
        dialog = show(qtbot, TypeNameDialog(session, longest))
        assert len(dialog.name_edit.text()) <= wt.NAME_MAX
        dialog.accept()
        assert inline_error(dialog) == ""


# ================================================================================================ fields table


def test_only_the_label_column_stretches_and_the_others_are_fixed(session, qtbot, rtl_app):
    editor = show(qtbot, FieldsEditor(session, ensure_demo_type(session)[0]))
    header = editor.view.table.horizontalHeader()
    modes = [header.sectionResizeMode(i) for i in range(editor.view.table.columnCount())]
    assert modes[0] == QHeaderView.ResizeMode.Stretch
    assert all(mode == QHeaderView.ResizeMode.Fixed for mode in modes[1:])  # nothing is measured per inserted cell


def test_every_cell_has_its_text_as_tooltip_and_empty_cells_have_none(session, qtbot, rtl_app):
    type_id = make_type(session)
    long_label = "טמפרטורת הסביבה הממוצעת בחדר הדגימות בשעת תחילת הניסוי הראשון של היום"
    field_id = make_field(session, type_id, "number", long_label, unit="מעלות")
    editor = show(qtbot, FieldsEditor(session, type_id))
    table = editor.view.table
    row = table.row_of(field_id)
    for column in range(table.columnCount()):
        item = table.item(row, column)
        assert item.toolTip() == item.text()
    assert table.item(row, 0).toolTip() == long_label and table.item(row, 3).text() == ""  # "required" is empty here


def test_the_table_columns_fit_their_headers_at_the_page_minimum(session, qtbot, rtl_app):
    editor = show(qtbot, FieldsEditor(session, ensure_demo_type(session)[0]))
    editor.resize(960 - 220, 600 - 220)
    editor.show()
    qtbot.wait(20)
    table = editor.view.table
    header = table.horizontalHeader()
    for column in range(1, table.columnCount()):
        assert table.columnWidth(column) >= header.sectionSizeHint(column)
    assert table.columnWidth(0) >= 200  # and the label column keeps a useful width


def test_refreshing_two_hundred_fields_is_quick_while_the_table_is_shown(session, qtbot, rtl_app):
    type_id = make_type(session)
    for i in range(200):
        make_field(session, type_id, ("text", "number", "date", "bool")[i % 4], f"שדה {i}")
    editor = show(qtbot, FieldsEditor(session, type_id))
    editor.resize(900, 500)
    editor.show()
    started = time.perf_counter()
    editor.refresh()
    assert time.perf_counter() - started < 3.0
    assert len(editor.field_ids()) == 200


def test_a_default_that_was_not_edited_is_not_sent_to_the_service(session, qtbot, rtl_app):
    """Renaming a field must not write (or validate) its default again: one audit row, naming only the label."""
    type_id = make_type(session)
    person = make_person(session, "מנחה מסוים")
    field_id = wt.create_field(session, type_id, "אחראי", "person", default=person)
    wt.create_field(session, type_id, "מספר", "number", default=7, key="number_field")
    before = audit_count(session.conn)
    dialog = show(qtbot, FieldDialog(session, type_id, field_id=field_id))
    dialog.label_edit.setText("אחראי ראשי")
    dialog.accept()
    rows = audit_rows(session.conn, "field_definition", field_id, "field_updated")
    assert audit_count(session.conn) == before + 1 and set(changes_of(rows[-1])) == {"label"}
    number = show(qtbot, FieldDialog(session, type_id, field_id=spec_id_of(session, type_id, "number_field")))
    number.help_edit.setPlainText("עזרה")
    number.accept()
    last = audit_rows(session.conn, "field_definition", operation="field_updated")[-1]
    assert set(changes_of(last)) == {"help_text"}  # the default 7 was not rewritten
    assert wt.get_field(session.conn, spec_id_of(session, type_id, "number_field")).default == 7


def test_a_default_that_was_edited_is_still_saved_and_an_archived_person_can_be_dropped(session, qtbot, rtl_app):
    type_id = make_type(session)
    person = make_person(session, "מי שעזב")
    field_id = wt.create_field(session, type_id, "אחראי", "person", default=person)
    people_service.archive_person(session, person)
    dialog = show(qtbot, FieldDialog(session, type_id, field_id=field_id))
    assert dialog.default_editor("person").value() == person  # shown as the archived person it is
    dialog.default_editor("person").set_value(None)
    dialog.accept()
    assert inline_error(dialog) == "" and wt.get_field(session.conn, field_id).default is None


# ================================================================================================ catalog


def test_every_catalog_key_used_by_the_editors_exists_and_is_hebrew():
    keys: set[str] = set()
    for name in (
        "ui/editors/worktype_dialog.py", "ui/editors/field_dialog.py", "ui/editors/field_choices.py",
        "ui/widgets/fields_table.py", "ui/editors/dialog_layout.py",
    ):  # fmt: skip
        text = (ROOT / "researchmanager" / name).read_text(encoding="utf-8")
        keys |= {k for k in re.findall(r'\bt\(\s*"([a-z_]+\.[a-z_0-9.]+)"', text) if not k.endswith(".")}
    assert {"wtdlg.name", "fielddlg.label", "fieldsed.add"} <= keys
    for key in sorted(keys):
        assert has_key(key), key
        sample = t(key, **{p: "x" for p in re.findall(r"\{(\w+)\}", t(key))})
        assert re.search("[א-ת]", sample) or key == "form.required_label", key


def test_the_parts_of_the_catalog_are_used():
    """Every key of this area's catalog part is referenced by code (no dead text)."""
    from researchmanager.i18n.he_ui_worktypes import PART

    sources = "\n".join(
        path.read_text(encoding="utf-8")
        for path in (ROOT / "researchmanager" / "ui").rglob("*.py")
        if path.name in {
            "worktype_dialog.py", "field_dialog.py", "field_choices.py", "fields_table.py", "metadata_form.py",
            "metadata_inputs.py",
        }
    )  # fmt: skip
    dynamic = ("wtdlg.mode.", "wtdlg.mode_hint.")
    unused = [key for key in PART if not key.startswith(dynamic) and f'"{key}"' not in sources]
    assert unused == [], unused
