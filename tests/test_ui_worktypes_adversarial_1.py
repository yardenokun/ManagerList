"""Adversarial review, lens 1 (behaviour and robustness) of the work type / custom field editors and MetadataForm.

The tests drive the real widgets like a hostile, hurried user: scripted input, stale tables after "another window"
changed the data, hostile names (HTML, bidi marks, NUL, 200+ characters), hundreds of rows, read-only sessions and
random monkey sequences. Nothing here may hang: every modal entry point (QDialog / QMenu / QMessageBox ``exec`` and the
``researchmanager.ui.dialogs`` helpers) is replaced by a scripted answer or a hard failure, and a watchdog kills the
process with a traceback if a single test runs for minutes.

The first half are robustness tests that pass (they stay as regression tests). The second half ("defects") names the
behaviours that are wrong today; each of those tests fails with the current implementation. Runs on ``bare_session``
(unseeded) so it does not depend on the seed code, which other work packages change.
"""

from __future__ import annotations

import faulthandler
import random
import sqlite3
import time

import pytest
from helpers_ui_worktypes import ensure_demo_type, overlapping_children
from helpers_worktypes import audit_count, make_choice_field, make_person, make_task, unique
from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication, QDialog, QMenu, QMessageBox, QToolButton
from uicheck import clipped_widgets

from researchmanager.core import people as people_service
from researchmanager.core import workspace as ws
from researchmanager.core import worktypes as wt
from researchmanager.database.connection import tx
from researchmanager.errors import RMError
from researchmanager.i18n import t
from researchmanager.ui import dialogs
from researchmanager.ui.editors.field_choices import ChoicesEditor, DraftChoice, apply_choice_changes
from researchmanager.ui.editors.field_dialog import FieldDialog
from researchmanager.ui.editors.worktype_dialog import (
    TypeNameDialog,
    WorkTypeDialog,
    duplicate_type_flow,
    edit_type_flow,
)
from researchmanager.ui.widgets.fields_table import FieldsEditor
from researchmanager.ui.widgets.metadata_form import (
    MetadataForm,
    PersonOption,
    by_key,
    load_form_specs,
    people_provider,
)

WATCHDOG_SECONDS = 170
ACCEPTED = QDialog.DialogCode.Accepted
REJECTED = QDialog.DialogCode.Rejected


# ================================================================================================ scaffolding


class Modals:
    """Everything the user would have been asked or told, recorded; unscripted modal windows fail the test."""

    def __init__(self) -> None:
        self.confirms: list[str] = []
        self.answer = True
        self.errors: list[str] = []


@pytest.fixture(autouse=True)
def modals(monkeypatch) -> Modals:
    """No real modal window can open (it would hang the run), and a watchdog bounds every test."""
    faulthandler.dump_traceback_later(WATCHDOG_SECONDS, exit=True)
    seen = Modals()

    def confirm(parent, text, **kwargs) -> bool:
        seen.confirms.append(text)
        return seen.answer

    monkeypatch.setattr(dialogs, "confirm", confirm)
    monkeypatch.setattr(dialogs, "info", lambda parent, text, **kw: pytest.fail(f"unexpected info: {text}"))
    monkeypatch.setattr(dialogs, "warn", lambda parent, text, **kw: pytest.fail(f"unexpected warn: {text}"))
    monkeypatch.setattr(dialogs, "choose", lambda *a, **k: pytest.fail("unexpected choose"))
    monkeypatch.setattr(
        dialogs, "show_error", lambda parent, error, **kw: seen.errors.append(error.user_message())
    )
    for cls in (QDialog, QMenu, QMessageBox):
        monkeypatch.setattr(cls, "exec", lambda self, *a, **k: pytest.fail(f"unscripted modal {type(self).__name__}"))
    yield seen
    faulthandler.cancel_dump_traceback_later()


def show(qtbot, widget):
    qtbot.addWidget(widget)
    return widget


def inline(dialog) -> str:
    """The inline error line of a dialog ('' while hidden)."""
    return dialog.error_label.text() if dialog.error_label.isVisibleTo(dialog) else ""


def live_labels(session, field_id: int) -> list[str]:
    return [c.label for c in wt.get_field(session.conn, field_id).choices if not c.archived]


def new_type(session, **kwargs) -> int:
    return wt.create_work_type(session, unique(), **kwargs)


def pick_icon_button(dialog: WorkTypeDialog, accessible_name: str) -> QToolButton:
    buttons = [b for b in dialog.icon_picker.findChildren(QToolButton) if b.accessibleName() == accessible_name]
    assert len(buttons) == 1
    return buttons[0]


# ================================================================================================ robustness (pass)


def test_read_only_session_every_slot_is_refused_and_writes_nothing(bare_session, make_workspace, qtbot, rtl_app, monkeypatch):
    path = make_workspace()
    writer = ws.open_workspace(path, read_only=False, actor="בודק")
    type_id, _people = ensure_demo_type(writer)
    writer.close()
    session = ws.open_workspace(path, read_only=True, actor="בודק")
    opened: list[FieldDialog] = []
    monkeypatch.setattr(FieldDialog, "exec", lambda self: opened.append(self) or int(REJECTED))
    try:
        editor = show(qtbot, FieldsEditor(session, type_id))
        editor.show()
        before = audit_count(session.conn)
        editor.select_field(editor.field_ids()[0])
        for call in (
            editor.add_field, editor.archive_selected, editor.restore_selected,
            lambda: editor.move_selected(1), lambda: editor.move_selected(-1),
        ):  # fmt: skip
            call()
        editor.archived_box.setChecked(True)
        editor.select_field(editor.field_ids()[-1])  # the archived legacy field
        editor.restore_selected()
        for entry in editor.context_entries(editor.current_field_id()):
            if entry is not None and entry[2]:
                entry[1]()  # every enabled entry of a read-only menu may only look
        assert opened and all(dialog.read_only for dialog in opened)  # "edit" only ever shows
        assert audit_count(session.conn) == before
        assert editor.add_button.isEnabled() is False and editor.restore_button.isEnabled() is False
        with pytest.raises(RMError):  # the dialog's own save is refused by the service too
            FieldDialog(session, type_id, field_id=editor.field_ids()[0]).perform_save()
        type_dialog = show(qtbot, WorkTypeDialog(session, work_type_id=type_id))
        assert type_dialog.read_only and type_dialog.save_button is None
        type_dialog.accept()
        assert audit_count(session.conn) == before
    finally:
        session.close()


def test_a_type_archived_behind_the_tables_back_is_survived(bare_session, qtbot, rtl_app, monkeypatch, modals):
    type_id, _people = ensure_demo_type(bare_session)
    opened: list[FieldDialog] = []
    monkeypatch.setattr(FieldDialog, "exec", lambda self: opened.append(self) or int(REJECTED))
    editor = show(qtbot, FieldsEditor(bare_session, type_id))
    editor.select_field(editor.field_ids()[0])
    wt.archive_work_type(bare_session, type_id)  # another window did it; the table is stale
    assert editor.editable  # still believes it may edit
    with qtbot.capture_exceptions() as exceptions:
        editor.add_field()
        editor.move_selected(1)
        editor.archive_selected()
    assert not exceptions
    assert opened and opened[0].read_only  # the dialog read the truth: view only
    assert modals.errors and all(message for message in modals.errors)
    editor.refresh()
    assert not editor.editable and not editor.add_button.isEnabled()


def test_a_field_deleted_behind_the_tables_back_is_survived(bare_session, qtbot, rtl_app, monkeypatch, modals):
    type_id = new_type(bare_session)
    keep = wt.create_field(bare_session, type_id, "נשאר", "text")
    gone = wt.create_field(bare_session, type_id, "נעלם", "text")
    monkeypatch.setattr(FieldDialog, "exec", lambda self: pytest.fail("a dialog for a missing field"))
    editor = show(qtbot, FieldsEditor(bare_session, type_id))
    editor.select_field(gone)
    try:
        bare_session.conn.execute("DELETE FROM field_definition WHERE id = ?", (gone,))  # a hostile direct delete
    except sqlite3.IntegrityError:
        pytest.skip("the schema refuses even this delete")
    with qtbot.capture_exceptions() as exceptions:
        editor.edit_selected()
        editor.archive_selected()
        editor.move_selected(-1)
    assert not exceptions
    assert modals.errors  # shown, not swallowed
    assert editor.field_ids() == [keep] and editor.current_field_id() is None


@pytest.mark.parametrize("seed", range(6))
def test_monkey_on_the_fields_editor_with_concurrent_changes(bare_session, qtbot, rtl_app, monkeypatch, modals, seed):
    rnd = random.Random(seed)
    session = bare_session
    type_id, _people = ensure_demo_type(session)
    other = new_type(session)
    counter = [0]
    modals.answer = True

    def scripted_dialog(self) -> int:
        if rnd.random() < 0.4:
            return int(REJECTED)
        counter[0] += 1
        if self.is_new:
            self.label_edit.setText(f"שדה {seed}-{counter[0]}")
            self.type_combo.set_value(rnd.choice(["text", "number", "choice", "date", "bool"]))
            if self.data_type() == "choice":
                self.choices_editor.add_choice(f"א{counter[0]}")
        else:
            self.label_edit.setText(f"שונה {seed}-{counter[0]}")
        self.accept()
        return int(self.result())

    monkeypatch.setattr(FieldDialog, "exec", scripted_dialog)
    editor = show(qtbot, FieldsEditor(session, type_id))
    editor.show()
    with qtbot.capture_exceptions() as exceptions:
        for _step in range(100):
            ids = editor.field_ids()
            op = rnd.choice(
                ["add", "edit", "arch", "rest", "up", "down", "toggle", "select", "ext_arch", "ext_add", "ext_move", "switch"]
            )
            if op == "add":
                editor.add_field()
            elif op == "edit":
                editor.edit_selected()
            elif op == "arch":
                editor.archive_selected()
            elif op == "rest":
                editor.restore_selected()
            elif op in ("up", "down"):
                editor.move_selected(-1 if op == "up" else 1)
            elif op == "toggle":
                editor.archived_box.setChecked(not editor.archived_box.isChecked())
            elif op == "select" and ids:
                editor.select_field(rnd.choice(ids))
            elif op == "ext_arch" and ids:
                try:
                    wt.archive_field(session, rnd.choice(ids))
                except RMError:
                    pass
            elif op == "ext_add":
                counter[0] += 1
                wt.create_field(session, type_id, f"חיצוני {seed}-{counter[0]}", "text")
            elif op == "ext_move":
                order = [spec.id for spec in wt.describe_fields(session.conn, type_id)]
                rnd.shuffle(order)
                wt.reorder_fields(session, type_id, order)
            elif op == "switch":
                editor.set_work_type(rnd.choice([type_id, other, None, 99999]))
                if editor.work_type_id is None:
                    editor.set_work_type(type_id)
            QApplication.processEvents()
    assert not exceptions, exceptions
    editor.refresh()
    shown = {spec.id for spec in wt.describe_fields(session.conn, type_id, editor.archived_box.isChecked())}
    assert set(editor.field_ids()) == shown  # whatever happened, the table ends up equal to the database
    assert all(message for message in modals.errors)


HOSTILE = [
    "", " ", " ", "‏", "‮", "<b>x</b>", "&amp;", "a\x00b", "\ud800", "x" * 201, "ש" * 200, "ש" * 1001,
    "-0", "1e999", "9" * 400, "0.1", "-5", "٣", "3,5", "NaN", "inf", "  7  ", "2026-02-30", "0", "1.5", "\n", "a\nb",
]  # fmt: skip


@pytest.mark.parametrize("seed", range(30))
def test_the_field_dialog_survives_hostile_input_and_never_fails_silently(bare_session, qtbot, rtl_app, seed):
    rnd = random.Random(seed)
    type_id = new_type(bare_session)
    dialog = show(qtbot, FieldDialog(bare_session, type_id))
    data_type = rnd.choice(["text", "longtext", "number", "date", "bool", "choice", "multichoice", "person", "resource"])
    dialog.type_combo.set_value(data_type)
    dialog.label_edit.setText(rnd.choice([*HOSTILE, unique("שדה")]))
    dialog.key_edit.setText(rnd.choice(["", "", "ab", "A", "a b", "x" * 41, "ok_key"]))
    dialog.help_edit.setPlainText(rnd.choice(HOSTILE))
    dialog.unit_edit.setText(rnd.choice(HOSTILE))
    dialog.required_box.setChecked(rnd.random() < 0.5)
    dialog.min_number.edit.setText(rnd.choice(HOSTILE))
    dialog.max_number.edit.setText(rnd.choice(HOSTILE))
    dialog.max_length.edit.setText(rnd.choice(HOSTILE))
    editor = dialog.default_editor()
    if data_type == "text":
        editor.widget.setText(rnd.choice(HOSTILE))
    elif data_type == "longtext":
        editor.widget.setPlainText(rnd.choice(HOSTILE))
    elif data_type == "number":
        editor.widget.edit.setText(rnd.choice(HOSTILE))
    elif data_type in ("choice", "multichoice"):
        for label in rnd.sample(HOSTILE, 3):
            dialog.choices_editor.add_choice(label)
    with qtbot.capture_exceptions() as exceptions:
        dialog.accept()
    assert not exceptions, exceptions
    if dialog.result() == ACCEPTED:
        assert wt.get_field(bare_session.conn, dialog.saved_field_id).data_type == data_type
    else:
        assert inline(dialog), "the dialog neither saved nor said why"


@pytest.mark.parametrize("seed", range(6))
def test_any_valid_option_draft_is_applied_exactly(bare_session, qtbot, rtl_app, seed):
    """Model based: random add / move / archive / restore / rename / recolour, then the database equals the draft."""
    rnd = random.Random(seed)
    type_id = new_type(bare_session)
    field_id, ids = make_choice_field(bare_session, type_id, ("א", "ב", "ג", "ד"), label="שדה")
    wt.archive_choice(bare_session, ids[3])
    editor = show(qtbot, ChoicesEditor())
    editor.set_choices(wt.get_field(bare_session.conn, field_id).choices)
    serial = 0
    for _step in range(40):
        drafts = editor.drafts()
        op = rnd.choice(["add", "move", "arch", "color", "rename"])
        serial += 1
        if op == "add":
            editor.add_choice(f"חדש {seed}-{serial}")
        elif drafts:
            draft = rnd.choice(drafts)
            if op == "move":
                editor.move_choice(draft.token, rnd.choice([-1, 1]))
            elif op == "arch":
                editor.toggle_archive(draft.token)
            elif op == "color":
                editor.recolor_choice(draft.token, rnd.choice([None, "#175cd3", "#18794e"]))
            else:
                editor.rename_choice(draft.token, f"שם {seed}-{serial}")  # always a fresh name: no label chains
    drafts = editor.drafts()
    with tx(bare_session.conn):
        apply_choice_changes(bare_session, field_id, drafts)
    after = wt.get_field(bare_session.conn, field_id).choices
    assert [(c.label, c.color) for c in after if not c.archived] == [(d.label, d.color) for d in drafts if not d.archived]
    assert sorted(c.label for c in after if c.archived) == sorted(d.label for d in drafts if d.archived)


@pytest.mark.parametrize("seed", range(10))
def test_the_form_survives_garbage_values(bare_session, qtbot, rtl_app, seed):
    garbage = [
        None, "", " ", "abc", 0, 1, -1, 3.5, True, False, float("nan"), float("inf"), -float("inf"), [], [1, 2], ("a",),
        {"a": 1}, {1, 2}, "2026-13-45", "2026-02-30", b"x", object(), "\x00", "\ud800", "<b>", [True], ["c1", "zz"], "c1",
        10**18,
    ]  # fmt: skip
    rnd = random.Random(seed)
    type_id, people = ensure_demo_type(bare_session)
    specs = load_form_specs(bare_session.conn, type_id)
    form = show(qtbot, MetadataForm(people=lambda: [PersonOption(v, k) for k, v in people.items()]))
    form.set_fields(specs)
    form.show()
    with qtbot.capture_exceptions() as exceptions:
        for _round in range(8):
            form.set_values({spec.key: rnd.choice(garbage) for spec in specs})
            form.values()
            form.changed_values()
            form.validate()
            form.validate(mark=False)
    assert not exceptions, exceptions


def test_rebuilding_the_form_over_and_over_leaks_neither_widgets_nor_exceptions(bare_session, qtbot, rtl_app):
    type_id, _people = ensure_demo_type(bare_session)
    specs = load_form_specs(bare_session.conn, type_id)
    form = show(qtbot, MetadataForm())
    form.show()
    form.set_fields(specs)
    QApplication.processEvents()
    baseline = len(QApplication.allWidgets())
    rnd = random.Random(7)
    with qtbot.capture_exceptions() as exceptions:
        for round_no in range(60):
            subset = [spec for spec in specs if rnd.random() < 0.7]
            form.set_fields(subset)
            form.set_values({})
            form.apply_defaults()
            form.validate()
            form.set_read_only(bool(round_no % 2))
            for spec in subset:
                form.mark_invalid(spec.key, "x")
    assert not exceptions
    form.set_fields(specs)
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    QApplication.processEvents()
    assert len(QApplication.allWidgets()) <= baseline + 5


def test_five_hundred_fields_stay_correct_through_moves_and_archives(bare_session, qtbot, rtl_app):
    """Correctness with many rows (the editor is not shown here; its speed when shown is a separate test)."""
    type_id = new_type(bare_session)
    kinds = ("text", "number", "date", "bool")
    ids = [wt.create_field(bare_session, type_id, f"שדה {i}", kinds[i % 4]) for i in range(500)]
    editor = show(qtbot, FieldsEditor(bare_session, type_id))
    assert editor.field_ids() == ids
    editor.select_field(ids[499])
    for _ in range(3):
        editor.move_selected(-1)
    assert editor.field_ids()[496] == ids[499] and editor.current_field_id() == ids[499]
    editor.select_field(ids[0])
    editor.move_selected(-1)  # already first: refused quietly
    assert editor.field_ids()[0] == ids[0]
    editor.select_field(ids[250])
    editor.archive_selected()
    assert len(editor.field_ids()) == 499
    editor.archived_box.setChecked(True)
    assert editor.field_ids()[-1] == ids[250] and len(editor.field_ids()) == 500
    form = show(qtbot, MetadataForm())
    form.set_fields(load_form_specs(bare_session.conn, type_id))
    assert len(form.keys()) == 499 and len(form.focus_order()) >= 499
    assert form.validate() == []


def test_hammering_the_move_buttons_keeps_a_valid_order(bare_session, qtbot, rtl_app):
    type_id = new_type(bare_session)
    ids = [wt.create_field(bare_session, type_id, f"שדה {i}", "text") for i in range(8)]
    editor = show(qtbot, FieldsEditor(bare_session, type_id))
    editor.select_field(ids[3])
    for _ in range(25):  # a very fast double-clicker
        editor.down_button.click()
    assert editor.field_ids()[-1] == ids[3]
    for _ in range(25):
        editor.up_button.click()
    assert editor.field_ids()[0] == ids[3]
    assert sorted(editor.field_ids()) == sorted(ids)
    assert [s.id for s in wt.describe_fields(bare_session.conn, type_id)] == editor.field_ids()


def test_accepting_a_dialog_twice_never_creates_two_rows(bare_session, qtbot, rtl_app):
    type_dialog = show(qtbot, WorkTypeDialog(bare_session))
    type_dialog.name_edit.setText(unique("כפול"))
    type_dialog.accept()
    first = type_dialog.saved_id
    type_dialog.accept()  # Enter held down / two quick clicks that both got through
    assert type_dialog.saved_id == first
    assert len([r for r in wt.list_work_types(bare_session.conn) if r["id"] == first]) == 1
    field_dialog = show(qtbot, FieldDialog(bare_session, first))
    field_dialog.label_edit.setText("שדה יחיד")
    field_dialog.type_combo.set_value("choice")
    field_dialog.choices_editor.add_choice("אפשרות")
    field_dialog.accept()
    field_dialog.accept()
    labels = [spec.label for spec in wt.describe_fields(bare_session.conn, first)]
    assert labels == ["שדה יחיד"]
    assert len(wt.describe_fields(bare_session.conn, first)[0].choices) == 1


def test_names_with_markup_and_bidi_marks_are_stored_and_shown_verbatim(bare_session, qtbot, rtl_app):
    name = "‮evil‬ <b>x</b> &amp; ‏שם‎ " + "ש" * 100
    dialog = show(qtbot, WorkTypeDialog(bare_session))
    dialog.name_edit.setText(name)
    dialog.accept()
    assert dialog.saved_id is not None and inline(dialog) == ""
    type_id = dialog.saved_id
    assert wt.get_work_type(bare_session.conn, type_id)["name"] == name.strip()
    label = "‮<img src=x>‬ & &mdash; ‏"
    field_dialog = show(qtbot, FieldDialog(bare_session, type_id))
    field_dialog.label_edit.setText(label)
    field_dialog.type_combo.set_value("multichoice")
    field_dialog.choices_editor.add_choice("<i>אחת</i> & שתיים")
    field_dialog.accept()
    assert inline(field_dialog) == ""
    editor = show(qtbot, FieldsEditor(bare_session, type_id))
    editor.show()
    table = editor.view.table
    assert table.item(0, 0).text() == label.strip()
    form = show(qtbot, MetadataForm())
    form.set_fields(load_form_specs(bare_session.conn, type_id))
    form.show()
    key = form.keys()[0]
    assert form.row_label(key).text() == label.strip() and form.row_label(key).textFormat().name == "PlainText"
    box = form.editor_widget(key).checkboxes()[0]
    assert box.text() == "<i>אחת</i> && שתיים"  # '&' doubled so Qt shows it, markup untouched
    for widget in (form, editor, field_dialog, dialog):
        assert not clipped_widgets(widget) or widget is form  # the form may scroll sideways, never paints over itself
    assert overlapping_children(form) == []


def test_very_long_names_do_not_paint_over_their_neighbours(bare_session, qtbot, rtl_app):
    type_id = wt.create_work_type(bare_session, "ס" * 200)
    unbroken, words = "ש" * 200, " ".join(["מילה"] * 40)[:200]
    wt.create_field(bare_session, type_id, unbroken, "text", help_text=words * 8, required=True)
    wt.create_field(bare_session, type_id, words, "number", unit="י" * 50)
    single = wt.create_field(bare_session, type_id, "בחירה", "choice")
    wt.add_choice(bare_session, single, "ב" * 200, color="#175cd3")
    form = show(qtbot, MetadataForm())
    form.set_fields(load_form_specs(bare_session.conn, type_id))
    form.resize(740, 600)
    form.show()
    qtbot.wait(50)
    assert overlapping_children(form) == []
    form.validate()
    assert overlapping_children(form) == []  # the inline errors fit in as well
    dialog = show(qtbot, WorkTypeDialog(bare_session, work_type_id=type_id))
    dialog.show()
    qtbot.wait(50)
    assert overlapping_children(dialog) == [] and clipped_widgets(dialog) == []
    field_dialog = show(qtbot, FieldDialog(bare_session, type_id, field_id=single))
    field_dialog.show()
    qtbot.wait(50)
    assert overlapping_children(field_dialog) == []


def test_every_slot_of_the_editor_without_a_type_is_a_quiet_no_op(bare_session, qtbot, rtl_app):
    editor = show(qtbot, FieldsEditor(bare_session, None))
    with qtbot.capture_exceptions() as exceptions:
        editor.add_field()
        editor.edit_selected()
        editor.archive_selected()
        editor.restore_selected()
        editor.move_selected(1)
        editor.refresh(select=5)
        editor.set_work_type(10**30)  # an id no row can have: falls back to "no type", no OverflowError
        editor.set_work_type(-1)
        editor.set_work_type(None)
        entries = editor.context_entries(None)
    assert not exceptions and [e[0] for e in entries] == [t("fieldsed.add")] and entries[0][2] is False


def test_flows_for_types_that_vanished_show_the_refusal_and_do_nothing(bare_session, qtbot, rtl_app, monkeypatch, modals):
    monkeypatch.setattr(TypeNameDialog, "exec", lambda self: pytest.fail("a dialog for a missing type"))
    monkeypatch.setattr(WorkTypeDialog, "exec", lambda self: pytest.fail("a dialog for a missing type"))
    assert duplicate_type_flow(None, bare_session, 99999) is None
    assert edit_type_flow(None, bare_session, 99999) is None
    assert len(modals.errors) == 2


# ================================================================================================ defects (fail today)


def test_DEFECT_shifting_option_names_down_one_place_must_save(bare_session, qtbot, rtl_app):
    """Level 1/2 -> level 2/3: every label in the draft is unique, so Save must work. It fails with
    "an active item of this name already exists" because the changes are written in list order and the first
    rename lands on a label the next option still holds."""
    type_id = new_type(bare_session)
    field_id, _ids = make_choice_field(bare_session, type_id, ("רמה 1", "רמה 2"), label="דרגה")
    dialog = show(qtbot, FieldDialog(bare_session, type_id, field_id=field_id))
    first, second = (d.token for d in dialog.choices_editor.drafts())
    assert dialog.choices_editor.rename_choice(second, "רמה 3")  # the editor accepts it: labels stay unique
    assert dialog.choices_editor.rename_choice(first, "רמה 2")
    dialog.accept()
    assert inline(dialog) == "", "a valid draft was refused on save"
    assert dialog.result() == ACCEPTED
    assert live_labels(bare_session, field_id) == ["רמה 2", "רמה 3"]


def test_DEFECT_swapping_two_option_names_must_save(bare_session, qtbot, rtl_app):
    type_id = new_type(bare_session)
    field_id, _ids = make_choice_field(bare_session, type_id, ("כן", "לא"), label="תשובה")
    dialog = show(qtbot, FieldDialog(bare_session, type_id, field_id=field_id))
    editor = dialog.choices_editor
    yes, no = (d.token for d in editor.drafts())
    assert editor.rename_choice(yes, "זמני") and editor.rename_choice(no, "כן") and editor.rename_choice(yes, "לא")
    dialog.accept()
    assert inline(dialog) == "", "a valid draft was refused on save"
    assert live_labels(bare_session, field_id) == ["לא", "כן"]


def test_DEFECT_restoring_an_option_whose_label_a_renamed_one_held_must_save(bare_session, qtbot, rtl_app):
    type_id = new_type(bare_session)
    field_id, ids = make_choice_field(bare_session, type_id, ("A1",), label="אפשרויות")
    wt.archive_choice(bare_session, ids[0])
    reuse = wt.add_choice(bare_session, field_id, "A1")  # allowed: the first one is archived
    dialog = show(qtbot, FieldDialog(bare_session, type_id, field_id=field_id))
    editor = dialog.choices_editor
    archived = next(d for d in editor.drafts() if d.archived)
    live = next(d for d in editor.drafts() if not d.archived)
    assert live.choice_id == reuse
    assert editor.rename_choice(live.token, "B1")
    assert editor.toggle_archive(archived.token)  # restore "A1": free in the draft, the live one is now "B1"
    dialog.accept()
    assert inline(dialog) == "", "a valid draft was refused on save"
    assert live_labels(bare_session, field_id) == ["B1", "A1"]


def test_DEFECT_apply_choice_changes_must_apply_a_valid_label_swap(bare_session):
    """The same defect one level down, without any widget."""
    type_id = new_type(bare_session)
    field_id, _ids = make_choice_field(bare_session, type_id, ("אחד", "שניים"), label="שדה")
    specs = wt.get_field(bare_session.conn, field_id).choices
    drafts = [DraftChoice.from_spec(i, spec) for i, spec in enumerate(specs, start=1)]
    drafts[0].label, drafts[1].label = "שניים", "אחד"
    with tx(bare_session.conn):
        apply_choice_changes(bare_session, field_id, drafts)
    assert live_labels(bare_session, field_id) == ["שניים", "אחד"]


@pytest.mark.parametrize("kind", ["choice", "multichoice"])
def test_DEFECT_removing_the_option_that_is_the_default_clears_the_default_input(bare_session, qtbot, rtl_app, kind):
    """A never-saved option is simply removed. The default input must forget it; today it keeps showing the removed
    option as a ticked "option that is not in the list"."""
    type_id = new_type(bare_session)
    dialog = show(qtbot, FieldDialog(bare_session, type_id))
    dialog.type_combo.set_value(kind)
    editor = dialog.choices_editor
    editor.add_choice("אחת")
    editor.add_choice("שתיים")
    first = editor.drafts()[0].token
    default = dialog.default_editor(kind)
    default.set_value(first if kind == "choice" else [first])
    assert default.value() is not None
    assert editor.toggle_archive(first)  # removed
    shown = (
        [default.widget.itemText(i) for i in range(default.widget.count())]
        if kind == "choice"
        else [box.text() for box in default.widget.checkboxes()]
    )
    assert not any(t("metaform.choice_unknown") in text for text in shown), shown
    assert default.value() is None


def test_DEFECT_a_bundled_icon_the_picker_does_not_offer_can_be_cleared(bare_session, qtbot, rtl_app):
    """The built-in project type ships with the icon "timeline" (a bundled icon that the picker does not list). The
    dialog keeps it when the picker is untouched - but explicitly choosing "no icon" must remove it."""
    type_id = new_type(bare_session, icon="timeline", applies_project=True)
    dialog = show(qtbot, WorkTypeDialog(bare_session, work_type_id=type_id))
    assert dialog.icon_picker.value() is None  # nothing is shown as selected
    pick_icon_button(dialog, t("icon.none")).click()
    dialog.accept()
    assert inline(dialog) == ""
    assert wt.get_work_type(bare_session.conn, type_id)["icon"] is None


def test_DEFECT_the_duplicate_dialog_must_not_suggest_a_name_that_is_taken(bare_session, qtbot, rtl_app):
    source = new_type(bare_session)
    first = show(qtbot, TypeNameDialog(bare_session, source))
    first.accept()
    assert first.saved_id is not None
    second = show(qtbot, TypeNameDialog(bare_session, source))  # duplicating the same type again
    second.accept()  # the user just confirms the suggestion
    assert inline(second) == "", "the suggested name was already taken"
    assert second.saved_id is not None


def test_DEFECT_the_duplicate_dialog_must_not_suggest_a_name_that_is_too_long(bare_session, qtbot, rtl_app):
    source = wt.create_work_type(bare_session, "ש" * 198)
    dialog = show(qtbot, TypeNameDialog(bare_session, source))
    dialog.accept()
    assert inline(dialog) == "", "the suggested name was longer than the limit"
    assert dialog.saved_id is not None


def test_DEFECT_saving_a_date_field_must_not_alter_rules_the_widget_cannot_show(bare_session, qtbot, rtl_app):
    """A date rule is any valid ISO date for the service. The date input only spans 1900-2200, so a rule outside is
    shown empty (or clamped) and the next Save silently drops / changes it, although the user touched the label."""
    type_id = new_type(bare_session)
    stored = {"min": "1850-01-01", "max": "2300-12-31"}
    field_id = wt.create_field(bare_session, type_id, "תאריך מקור", "date", rules=stored)
    dialog = show(qtbot, FieldDialog(bare_session, type_id, field_id=field_id))
    dialog.label_edit.setText("תאריך מקור מעודכן")
    dialog.accept()
    assert dict(wt.get_field(bare_session.conn, field_id).rules) == stored


def test_DEFECT_a_stored_date_outside_the_input_range_must_survive_a_form_round_trip(bare_session, qtbot, rtl_app):
    type_id = new_type(bare_session)
    field_id = wt.create_field(bare_session, type_id, "תאריך המסמך", "date", key="doc_date")
    other = wt.create_field(bare_session, type_id, "הערה", "text", key="note")
    task = make_task(bare_session, type_id)
    wt.set_values(bare_session, "task", task, {"doc_date": "1850-03-04"})
    specs = load_form_specs(bare_session.conn, type_id)
    form = show(qtbot, MetadataForm())
    form.set_fields(specs)
    form.set_values(by_key(specs, wt.get_values(bare_session.conn, "task", task)))
    form.editor("note").set_value("עודכן")  # the user edits another field and saves everything the form returns
    wt.set_values(bare_session, "task", task, form.values())
    stored = wt.get_values(bare_session.conn, "task", task)
    assert stored.get(other) == "עודכן"
    assert stored.get(field_id) == "1850-03-04", "the stored date was erased by an unrelated edit"


def test_DEFECT_a_field_whose_default_person_was_archived_can_still_be_renamed(bare_session, qtbot, rtl_app):
    type_id = new_type(bare_session)
    person = make_person(bare_session, "דנה כהן")
    field_id = wt.create_field(bare_session, type_id, "אחראי", "person", default=person)
    people_service.archive_person(bare_session, person)  # the service's own default_values() copes with exactly this
    dialog = show(qtbot, FieldDialog(bare_session, type_id, field_id=field_id))
    dialog.label_edit.setText("אחראי ראשי")  # nothing about the default is touched
    dialog.accept()
    assert inline(dialog) == "", "an untouched, still stored default blocked the edit"
    assert wt.get_field(bare_session.conn, field_id).label == "אחראי ראשי"


def test_DEFECT_apply_defaults_must_skip_a_default_person_that_is_archived(bare_session, qtbot, rtl_app):
    """Like ``worktypes.default_values``: a default whose person is no longer live is skipped - the service would
    refuse to store it on a new record (archived_ref)."""
    type_id = new_type(bare_session)
    person = make_person(bare_session, "רונית שלום")
    wt.create_field(bare_session, type_id, "אחראי", "person", key="owner", default=person)
    people_service.archive_person(bare_session, person)
    form = show(qtbot, MetadataForm(people=people_provider(bare_session.conn)))
    form.set_fields(load_form_specs(bare_session.conn, type_id))
    form.apply_defaults()
    assert form.values()["owner"] is None
    task = make_task(bare_session, type_id)
    wt.set_values(bare_session, "task", task, {k: v for k, v in form.values().items() if v is not None})  # no refusal


def test_DEFECT_five_hundred_fields_must_not_freeze_the_window_on_every_change(bare_session, qtbot, rtl_app):
    """Every add / move / archive refreshes the table. With the columns sized to their contents the refresh is
    quadratic once the widget is shown (50 rows 0.2 s, 200 rows 2.8 s, 500 rows ~25 s of frozen window)."""
    type_id = new_type(bare_session)
    kinds = ("text", "number", "date", "bool")
    for i in range(500):
        wt.create_field(bare_session, type_id, f"שדה {i}", kinds[i % 4])
    editor = show(qtbot, FieldsEditor(bare_session, type_id))
    editor.resize(900, 500)
    editor.show()
    started = time.perf_counter()
    editor.refresh()
    elapsed = time.perf_counter() - started
    assert len(editor.field_ids()) == 500
    assert elapsed < 8.0, f"refreshing 500 fields froze the window for {elapsed:.1f} s"
