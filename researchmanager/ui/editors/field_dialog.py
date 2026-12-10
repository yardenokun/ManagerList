"""FieldDialog: create or edit one custom field of a work type (spec section 10, services in ``core.worktypes``).

Create: label, optional key, data type, help, unit (numbers), required, default value, validation rules and - for
choice / multichoice - the options. Edit: the same, except that the stable ``key`` and the ``data_type`` are shown
but locked (the schema forbids changing them: archive the field and create a new one instead).

Validation rules are exactly the service's vocabulary (``worktypes.RULE_KEYS``): number ``min`` / ``max``, date
``min`` / ``max``, text and longtext ``max_length``. Nothing else exists (no regular expressions, nothing is ever
executed); the other data types have no rules, so none are offered.

Saving is one transaction: the field, its options and its default either all land or none does. The default of a
choice field is stored as the option's key, so it is written after the options exist. Every service refusal is
shown inline (the dialog stays open). An archived field or type, and a read-only session, open the dialog in
view-only mode.

What the dialog did not change it does not send: a stored default the dialog shows unchanged (a person who was
archived since) is not written again, and a date rule outside the date input's range is kept as it is, so renaming a
field or editing its help text can never fail on, or silently alter, them. The options are applied in an order that
keeps their labels unique at every step (``field_choices.apply_choice_changes``). The dialog opens with the cursor in
the label, every input has an accessible name and the keyboard can always leave the date inputs.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace

from PySide6.QtWidgets import QCheckBox, QLineEdit, QPlainTextEdit, QVBoxLayout, QWidget

from researchmanager.core import worktypes as wt
from researchmanager.core.workspace import WorkspaceSession
from researchmanager.core.worktypes import ChoiceSpec, FieldSpec
from researchmanager.database.connection import tx
from researchmanager.i18n import t
from researchmanager.ui.dialogs import LtrLineEdit
from researchmanager.ui.editors.dialog_layout import add_named_row, finish_dialog, plain_error_line
from researchmanager.ui.editors.field_choices import ChoicesEditor, DraftChoice, apply_choice_changes
from researchmanager.ui.widgets.forms import FormDialog
from researchmanager.ui.widgets.metadata_form import FieldEditor, PeopleProvider, make_editor, people_provider
from researchmanager.ui.widgets.metadata_inputs import DateInput, NumberInput, ensure_hit_target
from researchmanager.ui.widgets.pickers import ChoiceCombo

CHOICE_TYPES = ("choice", "multichoice")
RULE_TYPES = ("number", "date", "text", "longtext")
NO_DEFAULT_TYPES = ("resource",)  # linked in a later stage: no default can be offered yet
MIN_WIDTH = 620


def _draft_spec(data_type: str, unit: str | None = None, choices: tuple[ChoiceSpec, ...] = ()) -> FieldSpec:
    """A not-yet-saved spec, used to build the default-value input of a data type."""
    return FieldSpec(
        id=0, uid="", work_type_id=0, key="", label=t("fielddlg.default"), help=None, data_type=data_type,
        unit=unit, required=False, default=None, rules=wt.FrozenRules(), position=0, archived=False, choices=choices,
    )  # fmt: skip


def _number_rule(value: float | None) -> int | float | None:
    """A rule bound as the service stores it: whole numbers as integers."""
    if value is None:
        return None
    return int(value) if float(value).is_integer() else value


def _same_default(new: object, stored: object) -> bool:
    """True when the default the dialog holds is the stored one (lists and tuples of keys are the same thing)."""
    return _plain(new) == _plain(stored)


def _plain(default: object) -> object:
    return list(default) if isinstance(default, (list, tuple)) else default


class FieldDialog(FormDialog):
    """Create (``field_id=None``) or edit a custom field. After ``accept`` the saved id is ``saved_field_id``."""

    def __init__(
        self,
        session: WorkspaceSession,
        work_type_id: int,
        *,
        field_id: int | None = None,
        people: PeopleProvider | None = None,
        parent: QWidget | None = None,
    ) -> None:
        conn = session.conn
        work_type = wt.get_work_type(conn, work_type_id)
        field = wt.get_field(conn, field_id) if field_id is not None else None
        if field is not None and field.work_type_id != work_type_id:
            raise ValueError("the field belongs to another work type")
        archived = work_type["archived_at"] is not None or (field is not None and field.archived)
        super().__init__(
            t("fielddlg.title_new") if field is None else t("fielddlg.title_edit"),
            parent=parent,
            read_only=session.read_only or archived,
            min_width=MIN_WIDTH,
            intro=t("fielddlg.archived_intro") if archived and not session.read_only else "",
        )
        plain_error_line(self)
        self.session = session
        self.work_type_id = work_type_id
        self.saved_field_id: int | None = None
        self._field: FieldSpec | None = field
        self._people = people or people_provider(conn)
        self._defaults: dict[str, FieldEditor] = {}
        self._build_basics()
        self._build_default_row()
        self._build_rules_rows()
        self.unit_edit.textChanged.connect(self._unit_changed)
        self.choices_editor = ChoicesEditor()
        self.choices_editor.changed.connect(self._choices_changed)
        self.add_widget(self.choices_editor)
        self.type_combo.value_changed.connect(lambda _value: self._sync_type())
        if field is not None:
            self._load(field)
        else:
            self.choices_editor.set_choices(())
        self._sync_type()
        self.choices_editor.set_read_only(self.read_only)
        self.mark_clean()
        finish_dialog(self, self.label_edit)

    # ------------------------------------------------------------------ construction
    @property
    def is_new(self) -> bool:
        return self._field is None

    def _build_basics(self) -> None:
        self.label_edit = QLineEdit()
        add_named_row(self, t("fielddlg.label"), self.label_edit, required=True)
        self.key_edit = LtrLineEdit()
        add_named_row(
            self, t("fielddlg.key"), self.key_edit,
            hint=t("fielddlg.key_hint_new") if self.is_new else t("fielddlg.key_hint_saved"),
        )  # fmt: skip
        self.key_edit.setPlaceholderText(t("fielddlg.key_placeholder"))
        self.key_edit.setReadOnly(not self.is_new)
        self.type_combo = ChoiceCombo()
        add_named_row(
            self, t("fielddlg.data_type"), self.type_combo, hint="" if self.is_new else t("fielddlg.type_locked_hint")
        )
        self.type_combo.set_items([(label, name) for name, label in wt.field_type_choices()])
        self.type_combo.setEnabled(self.is_new and not self.read_only)
        self.help_edit = QPlainTextEdit()
        add_named_row(self, t("fielddlg.help"), self.help_edit, hint=t("fielddlg.help_hint"))
        self.help_edit.setFixedHeight(64)
        self.help_edit.setTabChangesFocus(True)
        self.unit_edit = QLineEdit()
        add_named_row(self, t("fielddlg.unit"), self.unit_edit, hint=t("fielddlg.unit_hint"))
        self.required_box = QCheckBox(t("fielddlg.required_box"))
        ensure_hit_target(self.required_box)
        self.add_row(t("fielddlg.required"), self.required_box, hint=t("fielddlg.required_hint"))

    def _build_default_row(self) -> None:
        holder = QWidget()
        column = QVBoxLayout(holder)
        column.setContentsMargins(0, 0, 0, 0)
        for data_type in wt.FIELD_TYPES:
            if data_type in NO_DEFAULT_TYPES:
                continue
            editor = make_editor(_draft_spec(data_type), self._people)
            self._defaults[data_type] = editor
            column.addWidget(editor.widget)
            self.track(editor.widget)
        self.default_holder = holder
        self.add_row(t("fielddlg.default"), holder, hint=t("fielddlg.default_hint"))

    def _build_rules_rows(self) -> None:
        self.min_number, self.max_number = NumberInput(), NumberInput()
        self.min_date, self.max_date = DateInput(), DateInput()
        self.max_length = NumberInput(unit=t("fielddlg.chars_unit"))
        add_named_row(self, t("fielddlg.number_min"), self.min_number, hint=t("fielddlg.limit_hint"))
        add_named_row(self, t("fielddlg.number_max"), self.max_number)
        add_named_row(self, t("fielddlg.date_min"), self.min_date, hint=t("fielddlg.limit_hint"))
        add_named_row(self, t("fielddlg.date_max"), self.max_date)
        add_named_row(self, t("fielddlg.max_length"), self.max_length, hint=t("fielddlg.limit_hint"))

    # ------------------------------------------------------------------ type-dependent visibility
    def data_type(self) -> str:
        return str(self.type_combo.value())

    def _set_row_visible(self, widget: QWidget, visible: bool) -> None:
        owner = widget if self.form.getWidgetPosition(widget)[0] >= 0 else widget.parentWidget()
        self.form.setRowVisible(owner, visible)

    def _sync_type(self) -> None:
        """Show only what the selected data type has: unit, default input, rules, options."""
        data_type = self.data_type()
        self._set_row_visible(self.unit_edit, data_type == "number")
        self._set_row_visible(self.min_number, data_type == "number")
        self._set_row_visible(self.max_number, data_type == "number")
        self._set_row_visible(self.min_date, data_type == "date")
        self._set_row_visible(self.max_date, data_type == "date")
        self._set_row_visible(self.max_length, data_type in ("text", "longtext"))
        self._set_row_visible(self.default_holder, data_type not in NO_DEFAULT_TYPES)
        for name, editor in self._defaults.items():
            editor.widget.setVisible(name == data_type)
        self.choices_editor.setVisible(data_type in CHOICE_TYPES)

    def _unit_changed(self, text: str) -> None:
        editor = self._defaults["number"]
        editor.set_spec(replace(editor.spec, unit=text.strip() or None))

    # ------------------------------------------------------------------ choices <-> default input
    def _choice_specs(self) -> tuple[ChoiceSpec, ...]:
        """The editor's options as specs whose ``id`` is the draft token (the default inputs list them)."""
        return tuple(
            ChoiceSpec(d.token, "", f"t{d.token}", d.label, d.color, position, d.archived)
            for position, d in enumerate(self.choices_editor.drafts())
        )

    def _choices_changed(self) -> None:
        self._mark_dirty()  # editing the options is an edit of the dialog (Cancel must ask before throwing it away)
        specs = self._choice_specs()
        for name in CHOICE_TYPES:
            editor = self._defaults[name]
            editor.set_spec(replace(editor.spec, choices=specs))
        self._drop_dead_defaults({d.token for d in self.choices_editor.drafts() if not d.archived})

    def _drop_dead_defaults(self, live: set[int]) -> None:
        """An option that is archived or was removed leaves the default (the service does the same when it archives
        an option); the default inputs must not keep offering it as an "option that is not in the list"."""
        single = self._defaults["choice"]
        if single.value() is not None and single.value() not in live:
            single.set_value(None)
        multi = self._defaults["multichoice"]
        ticked = tuple(multi.value() or ())  # type: ignore[arg-type]
        if any(token not in live for token in ticked):
            multi.set_value([token for token in ticked if token in live])

    # ------------------------------------------------------------------ loading an existing field
    def _load(self, spec: FieldSpec) -> None:
        self.label_edit.setText(spec.label)
        self.key_edit.setText(spec.key)
        self.type_combo.set_value(spec.data_type)
        self.help_edit.setPlainText(spec.help or "")
        self.unit_edit.setText(spec.unit or "")
        self.required_box.setChecked(spec.required)
        self._load_rules(spec)
        if spec.data_type in CHOICE_TYPES:
            self.choices_editor.set_choices(spec.choices)
            self._choices_changed()
        self._load_default(spec)

    def _load_rules(self, spec: FieldSpec) -> None:
        rules = spec.rules
        self.min_number.set_value(rules.get("min") if spec.data_type == "number" else None)  # type: ignore[arg-type]
        self.max_number.set_value(rules.get("max") if spec.data_type == "number" else None)  # type: ignore[arg-type]
        self.min_date.set_date_iso(str(rules["min"]) if spec.data_type == "date" and "min" in rules else None)
        self.max_date.set_date_iso(str(rules["max"]) if spec.data_type == "date" and "max" in rules else None)
        self.max_length.set_value(rules.get("max_length") if spec.data_type in ("text", "longtext") else None)  # type: ignore[arg-type]

    def _load_default(self, spec: FieldSpec) -> None:
        """Put the stored default into the input of the type (choice defaults are keys: map them to the drafts)."""
        if spec.default is None or spec.data_type in NO_DEFAULT_TYPES:
            return
        editor = self._defaults[spec.data_type]
        if spec.data_type not in CHOICE_TYPES:
            editor.set_value(spec.default)
            return
        keys = spec.default if isinstance(spec.default, tuple) else (spec.default,)
        tokens = []
        for key in keys:
            choice = spec.choice(str(key))
            draft = next((d for d in self.choices_editor.drafts() if choice and d.choice_id == choice.id), None)
            if draft is not None and not draft.archived:
                tokens.append(draft.token)
        editor.set_value(tokens[0] if spec.data_type == "choice" and tokens else tokens)

    # ------------------------------------------------------------------ validation and saving
    def validate(self) -> str | None:
        """Client-side checks with clearer messages than the generic service ones (the service still decides)."""
        data_type = self.data_type()
        default_editor = self._defaults.get(data_type)
        if default_editor is not None and default_editor.problem() is not None:
            return t("fielddlg.err_number")
        if data_type == "number":
            if not (self.min_number.is_valid() and self.max_number.is_valid()):
                return t("fielddlg.err_number")
            low, high = self.min_number.value(), self.max_number.value()
            if low is not None and high is not None and low > high:
                return t("fielddlg.err_range")
        if data_type in ("text", "longtext") and self._length_problem():
            return self._length_problem()
        if data_type == "date":
            low_date, high_date = self.min_date.date_iso(), self.max_date.date_iso()
            if low_date is not None and high_date is not None and low_date > high_date:
                return t("fielddlg.err_date_range")
        return None

    def _length_problem(self) -> str | None:
        """The maximum length must be empty (no limit) or a whole number between 1 and the data type's hard limit."""
        hard = wt.LONGTEXT_MAX if self.data_type() == "longtext" else wt.TEXT_MAX
        value = self.max_length.value()
        if not self.max_length.is_valid() or (value is not None and (not value.is_integer() or not 1 <= value <= hard)):
            return t("fielddlg.err_length", limit=hard)
        return None

    def _rules(self) -> dict[str, object]:
        """The rules the dialog shows, in the service's vocabulary (nothing for types without rules)."""
        data_type = self.data_type()
        rules: dict[str, object] = {}
        if data_type == "number":
            rules = {"min": _number_rule(self.min_number.value()), "max": _number_rule(self.max_number.value())}
        elif data_type == "date":
            rules = {"min": self.min_date.date_iso(), "max": self.max_date.date_iso()}
        elif data_type in ("text", "longtext"):
            length = self.max_length.value()
            rules = {"max_length": int(length) if length is not None else None}
        return {name: value for name, value in rules.items() if value is not None}

    def _plain_default(self) -> object:
        """The default of a non-choice field (``None`` = no default)."""
        editor = self._defaults.get(self.data_type())
        return editor.value() if editor is not None else None

    def _choice_default(self, field_id: int, ids: Mapping[int, int]) -> object:
        """The default of a choice field as option key(s), once the options exist (tokens -> ids -> keys)."""
        saved = wt.get_field(self.session.conn, field_id)
        live_tokens = {d.token for d in self.choices_editor.drafts() if not d.archived}
        value = self._defaults[self.data_type()].value()
        wanted = [value] if self.data_type() == "choice" and value is not None else list(value or ())  # type: ignore[arg-type]
        keys = [saved.choice(ids[token]).key for token in wanted if token in live_tokens]  # type: ignore[union-attr]
        if self.data_type() == "choice":
            return keys[0] if keys else None
        return keys or None

    def perform_save(self) -> None:
        self.session.require_writable()  # before the transaction: a read-only connection cannot even BEGIN
        with tx(self.session.conn):  # field, options and default: all or nothing
            field_id = self._save_field()
        self.saved_field_id = field_id

    def _save_field(self) -> int:
        data_type = self.data_type()
        is_choice = data_type in CHOICE_TYPES
        common: dict[str, object] = {"help_text": self.help_edit.toPlainText(), "required": self.required_box.isChecked()}
        if data_type == "number":
            common["unit"] = self.unit_edit.text()
        if data_type in RULE_TYPES:
            common["rules"] = self._rules()
        label = self.label_edit.text()
        if self._field is None:
            default = None if is_choice else self._plain_default()
            key = self.key_edit.text().strip() or None
            field_id = wt.create_field(self.session, self.work_type_id, label, data_type, key=key, default=default, **common)  # type: ignore[arg-type]
        else:
            field_id = self._field.id
            # A default that was not edited is not sent: the service validates a sent default like a new value, so a
            # stored default whose person was archived since would block every other edit of the field. (A choice
            # default is set below, once the options are saved.)
            if not is_choice and not _same_default(self._plain_default(), self._field.default):
                common["default"] = self._plain_default()
            wt.update_field(self.session, field_id, label=label, **common)
        if is_choice:
            ids = apply_choice_changes(self.session, field_id, self.choices_editor.drafts())
            default = self._choice_default(field_id, ids)
            if not _same_default(default, self._field.default if self._field is not None else None):
                wt.update_field(self.session, field_id, default=default)
        return field_id

    # ------------------------------------------------------------------ helpers for callers and tests
    def drafts(self) -> list[DraftChoice]:
        return self.choices_editor.drafts()

    def default_editor(self, data_type: str | None = None) -> FieldEditor | None:
        return self._defaults.get(data_type or self.data_type())
