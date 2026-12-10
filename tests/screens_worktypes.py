"""Screen registrations for the worktypes area (merged into tests/screens.py).

Add every QWidget subclass this area adds under researchmanager/ui (pages, dialogs, editors) here, with one or more
factories ``factory(env) -> widget`` (see tests/screen_env.py). Use ``open_session(env)`` for pages. Building blocks
without text of their own go into EXEMPT.

The editors (type / field dialogs, fields table, generated form and its inputs) are shown with an experiment-like
type of ten fields of every kind (``helpers_ui_worktypes.ensure_demo_type``, idempotent per workspace).
"""

from __future__ import annotations

from PySide6.QtWidgets import QVBoxLayout, QWidget

from helpers_ui_worktypes import ensure_demo_type, ensure_type
from researchmanager.core import worktypes as wt
from researchmanager.ui.editors.field_choices import ChoicesEditor
from researchmanager.ui.editors.field_dialog import FieldDialog
from researchmanager.ui.editors.worktype_dialog import TypeNameDialog, WorkTypeDialog
from researchmanager.ui.pages.worktypes import WorkTypesPage
from researchmanager.ui.widgets.fields_table import FieldsEditor
from researchmanager.ui.widgets.metadata_form import MetadataForm, load_form_specs, people_provider
from researchmanager.ui.widgets.metadata_inputs import BoolInput, ChoiceItem, DateInput, MultiChoiceInput, NumberInput
from screen_env import ScreenEnv, open_session  # noqa: F401


def _demo(env: ScreenEnv, read_only: bool = False):
    """A session (read-only on request) on a workspace that holds the demo type: ``(session, type id)``."""
    writer = open_session(env)
    type_id, _people = ensure_demo_type(writer)
    if not read_only:
        return writer, type_id
    writer.close()
    env.sessions.remove(writer)
    return open_session(env, read_only=True), type_id


def _field_id(session, type_id: int, key: str) -> int:
    return next(spec.id for spec in wt.describe_fields(session.conn, type_id, True) if spec.key == key)


def work_type_dialog_new(env):
    return WorkTypeDialog(open_session(env))


def work_type_dialog_edit(env):
    session, type_id = _demo(env)
    return WorkTypeDialog(session, work_type_id=type_id)


def work_type_dialog_read_only(env):
    session, type_id = _demo(env, read_only=True)
    return WorkTypeDialog(session, work_type_id=type_id)


def type_name_dialog(env):
    session, type_id = _demo(env)
    return TypeNameDialog(session, type_id)


def field_dialog_new(env):
    session, type_id = _demo(env)
    return FieldDialog(session, type_id)


def field_dialog_number(env):
    session, type_id = _demo(env)
    return FieldDialog(session, type_id, field_id=_field_id(session, type_id, "temperature"))


def field_dialog_choice(env):
    session, type_id = _demo(env)
    return FieldDialog(session, type_id, field_id=_field_id(session, type_id, "equipment"))


def field_dialog_read_only(env):
    session, type_id = _demo(env, read_only=True)
    return FieldDialog(session, type_id, field_id=_field_id(session, type_id, "outcome"))


def choices_editor(env):
    session, type_id = _demo(env)
    editor = ChoicesEditor()
    editor.set_choices(wt.get_field(session.conn, _field_id(session, type_id, "equipment")).choices)
    editor.set_error("שם האפשרות אינו יכול להיות ריק.")
    return editor


def fields_editor(env):
    session, type_id = _demo(env)
    editor = FieldsEditor(session, type_id)
    editor.archived_box.setChecked(True)
    editor.select_field(_field_id(session, type_id, "runs"))
    return editor


def fields_editor_empty(env):
    session = open_session(env)
    return FieldsEditor(session, ensure_type(session, "סוג ריק לבדיקה"))


def fields_editor_no_type(env):
    return FieldsEditor(open_session(env), None)


def fields_editor_read_only(env):
    session, type_id = _demo(env, read_only=True)
    return FieldsEditor(session, type_id)


def metadata_form(env):
    session, type_id = _demo(env)
    form = MetadataForm(people=people_provider(session.conn))
    form.set_fields(load_form_specs(session.conn, type_id))
    form.apply_defaults()
    return form


def metadata_form_invalid(env):
    form = metadata_form(env)
    form.validate()
    return form


def metadata_form_read_only(env):
    session, type_id = _demo(env, read_only=True)
    form = MetadataForm(people=people_provider(session.conn))
    form.set_fields(load_form_specs(session.conn, type_id))
    form.set_read_only(True)
    return form


def metadata_form_empty(env):
    return MetadataForm()


def inputs(env):
    """The typed inputs side by side (they have no text of their own beyond their labels): an empty date and one
    outside the picker's range (kept, shown with its hint)."""
    host = QWidget()
    layout = QVBoxLayout(host)
    number = NumberInput(unit="מ״ל")
    number.set_value(-12.5)
    boolean = BoolInput()
    boolean.set_value(False)
    options = MultiChoiceInput()
    options.set_choices([ChoiceItem(1, "אפשרות א", False, "#175cd3"), ChoiceItem(2, "אפשרות ישנה", True)])
    options.set_values([2])
    empty_date, kept_date = DateInput(), DateInput()
    kept_date.set_date_iso("1850-03-04")
    for widget in (number, empty_date, kept_date, boolean, options):
        layout.addWidget(widget)
    return host


SCREENS: dict[str, list] = {
    "WorkTypesPage": [lambda env: WorkTypesPage(env.controller, open_session(env))],
    "WorkTypeDialog": [work_type_dialog_new, work_type_dialog_edit, work_type_dialog_read_only],
    "TypeNameDialog": [type_name_dialog],
    "FieldDialog": [field_dialog_new, field_dialog_number, field_dialog_choice, field_dialog_read_only],
    "ChoicesEditor": [choices_editor],
    "FieldsEditor": [fields_editor, fields_editor_empty, fields_editor_no_type, fields_editor_read_only],
    "MetadataForm": [metadata_form, metadata_form_invalid, metadata_form_read_only, metadata_form_empty],
    "NumberInput": [inputs],
    "DateInput": [inputs],
    "BoolInput": [inputs],
    "MultiChoiceInput": [inputs],
}
EXEMPT: set[str] = set()
MIN_SIZE: dict[str, tuple[int, int]] = {
    "FieldsEditor": (960 - 220, 600 - 220),  # lives inside the builder page: page minimum minus sidebar and header
    "MetadataForm": (960 - 220, 600 - 220),
}
