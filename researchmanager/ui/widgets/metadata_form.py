"""MetadataForm: an input form generated from the custom-field metadata of a work type (spec section 10).

The form is built from a list of ``FieldSpec`` (``core.worktypes.describe_fields``) and owns no data: the host passes
values in (``set_values``) and reads them back (``values``). It never touches the database; people for "person"
fields come from an explicit provider argument (``load_people`` / ``people_provider`` fill it from a connection).

One widget per data type
------------------------
============  ==========================================================================================
text          single-line field
longtext      multi-line field (Tab moves on)
number        ``NumberInput``: can be empty (never a silent 0); the unit is shown next to it
date          ``NullableDateEdit`` (dd/MM/yyyy, can be empty)
bool          ``BoolInput``: yes / no / not answered. A checkbox cannot tell "no" from "not answered", and a
              required Boolean must be answered explicitly, so the control has three states
choice        combo box; a stored value that was archived since stays visible (dimmed, "בארכיון")
multichoice   checkable list, same rule for archived options
person        combo box of the ACTIVE people, plus the currently stored person even if archived
resource      DISABLED with an explanation: resources are linked in a later stage (nothing is faked)
============  ==========================================================================================

Values
------
``values()`` returns ``{field key: value}`` with ``None`` for empty: text -> str, number -> float, date -> ISO str,
bool -> bool, choice / person -> int id, multichoice -> tuple of choice ids. These are exactly the forms
``core.worktypes.set_values`` accepts, so ``set_values(session, kind, id, form.values())`` works as is.
``set_values`` accepts the same, and choices also by key (what field defaults hold). Fields that cannot be edited
here (resources) are NOT part of ``values()``: saving the form can never clear a stored link.

Archived fields in the list are ignored (the service refuses values for them). Pass specs from
``load_form_specs`` so archived *choices* are present: a stored archived choice is then shown, not lost.

A stored date the date input cannot offer (outside 1900-2200, which the service accepts) is shown, kept and returned
by ``values()`` until the user picks another date or clears it: saving everything the form returns after an edit of
an unrelated field never erases a value.

Validation (``validate``) mirrors the service: required, number bounds, text length, date bounds, and the choice and
person references (an option or person that is archived or unknown is refused, unless it is the stored value).
A value that equals the one that was set (``set_values``) is not re-checked, like ``set_values`` in the service
(rules and references apply to values that are set from then on). Required fields are reported but never block
anything by themselves: the host decides (a draft must stay saveable).

Defaults (``apply_defaults``) are for NEW items: every field with a default takes it, except a default whose option
or person has been archived since (like ``worktypes.default_values``). The defaults become the baseline, so
``changed_values()`` is empty right after and a host that creates an item must save ``values()``, not
``changed_values()``.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any

from PySide6.QtCore import QEvent, QSize, Qt, Signal
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (
    QGridLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from researchmanager.core import people as people_service
from researchmanager.core import worktypes as wt
from researchmanager.core.worktypes import FieldSpec
from researchmanager.errors import RMError
from researchmanager.i18n import fmt_iso_date, t
from researchmanager.ui import theme
from researchmanager.ui.widgets.metadata_inputs import (
    BoolInput,
    ChoiceItem,
    DateInput,
    MultiChoiceInput,
    NumberInput,
    chip_icon,
    disabled_input_css,
    format_number,
    option_label,
    scrollbar_margins,
)
from researchmanager.ui.widgets.pickers import ChoiceCombo

LONGTEXT_HEIGHT = 100
LABEL_MAX_WIDTH = 240
LABEL_SLACK = 12  # room next to a label's text so that a label of normal length never wraps
DATE_MAX_WIDTH = 260
ROW_GAP = 14
TALL_EDITORS = ("longtext", "multichoice")  # their label stays at the top; every other row is one line high
EDITOR_ROLES = ("text", "longtext", "number", "date", "bool", "choice", "multichoice", "person", "resource")


# ======================================================================================================== data helpers


@dataclass(frozen=True)
class PersonOption:
    """A person the "person" fields can offer. Archived people are offered only while they are the stored value."""

    id: int
    name: str
    archived: bool = False


PeopleProvider = Callable[[], Sequence[PersonOption]]


def load_people(conn: Any) -> list[PersonOption]:
    """All people (archived ones flagged), active first, read from a connection (works on read-only sessions)."""
    return [
        PersonOption(int(row["id"]), str(row["display_name"]), row["archived_at"] is not None)
        for row in people_service.list_people(conn, include_archived=True)
    ]


def people_provider(conn: Any) -> PeopleProvider:
    """A provider that reads the people from ``conn`` each time it is asked (so a new person shows up at once)."""
    return lambda: load_people(conn)


def load_form_specs(conn: Any, work_type_id: int) -> list[FieldSpec]:
    """The live fields of a type for a form: archived fields left out, archived CHOICES kept (so a record that
    still holds one can show it)."""
    return [spec for spec in wt.describe_fields(conn, work_type_id, include_archived=True) if not spec.archived]


def by_key(specs: Iterable[FieldSpec], by_id: Mapping[int, object]) -> dict[str, object]:
    """Translate service values keyed by field id (``get_values`` / ``default_values``) to form values by key."""
    return {spec.key: by_id[spec.id] for spec in specs if spec.id in by_id}


def _is_id(value: object) -> bool:
    """A row id the database could hold. Anything else (``True``, ``0``, an integer beyond 64 bits) is not a
    reference to a choice or person, and a combo box cannot even carry such a number as item data."""
    return isinstance(value, int) and not isinstance(value, bool) and 0 < value <= wt.DB_INT_MAX


def _resolve_choice(spec: FieldSpec, ref: object) -> int | None:
    """A choice reference (id or key) as an id; ids that are not (or no longer) in the spec are kept so the
    stored value stays visible; an unknown key cannot become an id and is dropped."""
    if _is_id(ref):
        return int(ref)  # type: ignore[arg-type]
    if isinstance(ref, str):
        found = spec.choice(ref.strip())
        return found.id if found else None
    return None


# ======================================================================================================== rule checks


def rule_problem(spec: FieldSpec, value: object) -> str | None:
    """Hebrew message when a non-empty ``value`` breaks the field's validation rules, else ``None``."""
    rules = spec.rules
    if spec.data_type in ("text", "longtext") and isinstance(value, str):
        hard = wt.TEXT_MAX if spec.data_type == "text" else wt.LONGTEXT_MAX
        limit = min(int(rules.get("max_length", hard)), hard)  # type: ignore[call-overload]
        return t("error.fieldvalue_too_long", field=spec.label, limit=limit) if len(value) > limit else None
    low, high = rules.get("min"), rules.get("max")
    if spec.data_type == "number" and isinstance(value, (int, float)):
        if low is not None and value < low:  # type: ignore[operator]
            return t("error.fieldvalue_too_small", field=spec.label, limit=format_number(low))  # type: ignore[arg-type]
        if high is not None and value > high:  # type: ignore[operator]
            return t("error.fieldvalue_too_large", field=spec.label, limit=format_number(high))  # type: ignore[arg-type]
    if spec.data_type == "date" and isinstance(value, str):
        if low is not None and value < str(low):
            return t("error.fieldvalue_too_small", field=spec.label, limit=fmt_iso_date(str(low)))
        if high is not None and value > str(high):
            return t("error.fieldvalue_too_large", field=spec.label, limit=fmt_iso_date(str(high)))
    return None


# ======================================================================================================== editors


class FieldEditor:
    """Binds one ``FieldSpec`` to an input widget. Plain Python (no QObject): ``on_change`` is called on every edit.

    ``value()`` is ``None`` when empty; ``problem()`` reports input that cannot be turned into a value (a number
    field that holds text). ``editable`` is False for fields the form can only display (resources).
    """

    editable = True

    def __init__(self, spec: FieldSpec, people: PeopleProvider | None = None) -> None:
        self.spec = spec
        self._people = people
        self.on_change: Callable[[], None] | None = None
        self.note = ""
        self._busy = False
        self.widget: QWidget = self._create()
        self._populate()
        self._name_inputs()

    # --- to implement
    def _create(self) -> QWidget:
        raise NotImplementedError

    def _populate(self) -> None:
        """Fill the freshly created widget from the spec (choices, people); runs once ``self.widget`` exists."""

    def value(self) -> object:
        raise NotImplementedError

    def set_value(self, value: object) -> None:
        raise NotImplementedError

    # --- shared
    def _name_inputs(self) -> None:
        """Accessible names: the field label names the input. Composite inputs whose parts show their own text (the
        yes / no radio buttons, the option check boxes) keep that text in their names ("<label>: כן")."""
        label = self.spec.label
        self.widget.setAccessibleName(label)
        name_parts = getattr(self.widget, "set_accessible_context", None)
        if callable(name_parts):
            name_parts(label)
        else:
            name = getattr(self.widget, "set_accessible_name", None)
            if callable(name):
                name(label)
            else:
                self.focus_widget().setAccessibleName(label)

    def focus_widget(self) -> QWidget:
        return self.widget

    def focus_chain(self) -> list[QWidget]:
        """Every focusable widget of the editor in tab order (composite editors have several)."""
        return [self.focus_widget()]

    def problem(self) -> str | None:
        return None

    def set_spec(self, spec: FieldSpec) -> None:
        """New metadata for the same field (its choices or unit changed); the value is kept where possible."""
        self.spec = spec

    def set_people(self, people: PeopleProvider | None) -> None:
        self._people = people

    def set_enabled(self, enabled: bool) -> None:
        if self.editable:
            self.widget.setEnabled(enabled)

    def _changed(self) -> None:
        if not self._busy and self.on_change is not None:
            self.on_change()


class _TextEditor(FieldEditor):
    def _create(self) -> QWidget:
        edit = QLineEdit()
        edit.textChanged.connect(lambda _text: self._changed())
        return edit

    def value(self) -> object:
        return self.widget.text().strip() or None  # type: ignore[attr-defined]

    def set_value(self, value: object) -> None:
        self.widget.setText("" if value is None else str(value))  # type: ignore[attr-defined]


class _LongTextEditor(FieldEditor):
    def _create(self) -> QWidget:
        edit = QPlainTextEdit()
        edit.setTabChangesFocus(True)
        edit.setFixedHeight(LONGTEXT_HEIGHT)
        # Fixed height means fixed: the default Expanding policy would make the form layout hand it spare height
        edit.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        edit.textChanged.connect(self._changed)
        return edit

    def value(self) -> object:
        return self.widget.toPlainText().strip() or None  # type: ignore[attr-defined]

    def set_value(self, value: object) -> None:
        self.widget.setPlainText("" if value is None else str(value))  # type: ignore[attr-defined]


class _NumberEditor(FieldEditor):
    def _create(self) -> QWidget:
        number = NumberInput(unit=self.spec.unit)
        number.value_changed.connect(lambda _v: self._changed())
        return number

    def focus_widget(self) -> QWidget:
        return self.widget.edit  # type: ignore[attr-defined]

    def value(self) -> object:
        return self.widget.value()  # type: ignore[attr-defined]

    def set_value(self, value: object) -> None:
        number = value if isinstance(value, (int, float)) and not isinstance(value, bool) else None
        self.widget.set_value(number)  # type: ignore[attr-defined]

    def problem(self) -> str | None:
        return None if self.widget.is_valid() else t("metaform.err_number", field=self.spec.label)  # type: ignore[attr-defined]

    def set_spec(self, spec: FieldSpec) -> None:
        super().set_spec(spec)
        self.widget.set_unit(spec.unit)  # type: ignore[attr-defined]


class _DateEditor(FieldEditor):
    def _create(self) -> QWidget:
        edit = DateInput()
        edit.setMaximumWidth(DATE_MAX_WIDTH)
        edit.changed.connect(self._changed)
        return edit

    def focus_widget(self) -> QWidget:
        return self.widget.edit  # type: ignore[attr-defined]

    def focus_chain(self) -> list[QWidget]:
        return [self.widget.edit, self.widget.clear_button]  # type: ignore[attr-defined]

    def value(self) -> object:
        return self.widget.date_iso()  # type: ignore[attr-defined]

    def set_value(self, value: object) -> None:
        iso = value.isoformat() if isinstance(value, date) else value
        self.widget.set_date_iso(iso if isinstance(iso, str) else None)  # type: ignore[attr-defined]


class _BoolEditor(FieldEditor):
    def _create(self) -> QWidget:
        box = BoolInput()
        box.value_changed.connect(lambda _v: self._changed())
        return box

    def focus_widget(self) -> QWidget:
        return self.widget.yes_button  # type: ignore[attr-defined]

    def focus_chain(self) -> list[QWidget]:
        box = self.widget
        return [box.yes_button, box.no_button, box.clear_button]  # type: ignore[attr-defined]

    def value(self) -> object:
        return self.widget.value()  # type: ignore[attr-defined]

    def set_value(self, value: object) -> None:
        self.widget.set_value(value if isinstance(value, bool) else None)  # type: ignore[attr-defined]


def _dim_item(combo: ChoiceCombo, index: int) -> None:
    combo.setItemData(index, QBrush(QColor(theme.current().muted)), Qt.ItemDataRole.ForegroundRole)


class _ChoiceEditor(FieldEditor):
    def _create(self) -> QWidget:
        combo = ChoiceCombo(allow_none=True)
        combo.value_changed.connect(lambda _v: self._changed())
        return combo

    def _populate(self) -> None:
        self._render(None)

    def value(self) -> object:
        return self.widget.value()  # type: ignore[attr-defined]

    def set_value(self, value: object) -> None:
        self._render(_resolve_choice(self.spec, value))

    def set_spec(self, spec: FieldSpec) -> None:
        current = self.value()
        super().set_spec(spec)
        self._render(current if _is_id(current) else None)

    def _render(self, selected: int | None) -> None:
        """Offer the live choices, plus the selected one even if archived (dimmed) or unknown."""
        combo: ChoiceCombo = self.widget  # type: ignore[assignment]
        spec = self.spec
        shown = [c for c in spec.choices if not c.archived or c.id == selected]
        items = [(option_label(c.label, c.archived), c.id) for c in shown]
        known = {c.id for c in spec.choices}
        if selected is not None and selected not in known:
            items.append((t("metaform.choice_unknown"), selected))
        self._busy = True
        try:
            combo.set_items(items, keep=False)
            for offset, choice in enumerate(shown, start=1):
                combo.setItemIcon(offset, chip_icon(choice.color))
                if choice.archived:
                    _dim_item(combo, offset)
            if selected is not None and selected not in known:
                _dim_item(combo, combo.count() - 1)
            combo.set_value(selected)
        finally:
            self._busy = False


class _MultiChoiceEditor(FieldEditor):
    def _create(self) -> QWidget:
        box = MultiChoiceInput()
        box.value_changed.connect(lambda _v: self._changed())
        return box

    def _populate(self) -> None:
        self._render(())

    def focus_widget(self) -> QWidget:
        boxes = self.widget.checkboxes()  # type: ignore[attr-defined]
        return boxes[0] if boxes else self.widget

    def focus_chain(self) -> list[QWidget]:
        return self.widget.checkboxes() or [self.widget]  # type: ignore[attr-defined]

    def value(self) -> object:
        ticked = self.widget.values()  # type: ignore[attr-defined]
        return tuple(ticked) or None

    def set_value(self, value: object) -> None:
        refs = value if isinstance(value, (list, tuple, set, frozenset)) else ()
        ids = [found for ref in refs if (found := _resolve_choice(self.spec, ref)) is not None]
        self._render(ids)

    def set_spec(self, spec: FieldSpec) -> None:
        current = self.value()
        super().set_spec(spec)
        self._render(current if isinstance(current, tuple) else ())

    def _render(self, selected: Iterable[int]) -> None:
        chosen = set(selected)
        known = {c.id for c in self.spec.choices}
        items = [
            ChoiceItem(c.id, c.label, c.archived, c.color) for c in self.spec.choices if not c.archived or c.id in chosen
        ]
        items += [ChoiceItem(cid, t("metaform.choice_unknown"), True) for cid in sorted(chosen - known)]
        self._busy = True
        try:
            self.widget.set_choices(items)  # type: ignore[attr-defined]
            self.widget.set_values(chosen)  # type: ignore[attr-defined]
        finally:
            self._busy = False


class _PersonEditor(FieldEditor):
    def _create(self) -> QWidget:
        combo = ChoiceCombo(allow_none=True)
        combo.value_changed.connect(lambda _v: self._changed())
        return combo

    def _populate(self) -> None:
        self._render(None)

    def value(self) -> object:
        return self.widget.value()  # type: ignore[attr-defined]

    def set_value(self, value: object) -> None:
        self._render(int(value) if _is_id(value) else None)  # type: ignore[arg-type]

    def set_people(self, people: PeopleProvider | None) -> None:
        super().set_people(people)
        current = self.value()
        self._render(int(current) if _is_id(current) else None)  # type: ignore[arg-type]

    def _render(self, selected: int | None) -> None:
        """Active people, plus the selected person even if archived (dimmed, "בארכיון") or no longer listed."""
        combo: ChoiceCombo = self.widget  # type: ignore[assignment]
        options = list(self._people()) if self._people is not None else []
        items = [(person.name, person.id) for person in options if not person.archived]
        extra: str | None = None
        if selected is not None and selected not in {pid for _name, pid in items}:
            match = next((person for person in options if person.id == selected), None)
            extra = option_label(match.name, True) if match else t("metaform.person_unknown")
            items.append((extra, selected))
        self._busy = True
        try:
            combo.set_items(items, keep=False)
            if extra is not None:
                _dim_item(combo, combo.count() - 1)
            combo.set_value(selected)
        finally:
            self._busy = False


class _ResourceEditor(FieldEditor):
    """Resources are linked in the storage phase: until then the field is shown disabled, with the reason."""

    editable = False

    def _create(self) -> QWidget:
        self.note = t("metaform.resource_later")
        edit = QLineEdit()
        edit.setEnabled(False)
        edit.setText(t("metaform.resource_none"))
        return edit

    def value(self) -> object:
        return None

    def set_value(self, value: object) -> None:
        linked = _is_id(value)
        self.widget.setText(t("metaform.resource_linked") if linked else t("metaform.resource_none"))  # type: ignore[attr-defined]


_EDITORS: Mapping[str, type[FieldEditor]] = {
    "text": _TextEditor,
    "longtext": _LongTextEditor,
    "number": _NumberEditor,
    "date": _DateEditor,
    "bool": _BoolEditor,
    "choice": _ChoiceEditor,
    "multichoice": _MultiChoiceEditor,
    "person": _PersonEditor,
    "resource": _ResourceEditor,
}


def make_editor(spec: FieldSpec, people: PeopleProvider | None = None) -> FieldEditor:
    """The input widget (wrapped) for one field spec; the right editor class is chosen by the data type."""
    return _EDITORS[spec.data_type](spec, people)


# ======================================================================================================== the form


def _plain_label(text: str) -> QLabel:
    """A word-wrapped label for user-defined text: never interpreted as rich text, no '&' mnemonics."""
    label = QLabel()
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setText(text)
    label.setWordWrap(True)
    return label


@dataclass
class _Row:
    spec: FieldSpec
    editor: FieldEditor
    label: QLabel
    error: QLabel
    holder: QWidget
    initial: object = None


class MetadataForm(QWidget):
    """The generated form. See the module docstring for the value and validation contract."""

    value_changed = Signal(str)  # the key of the field that was edited by the user

    def __init__(self, parent: QWidget | None = None, *, people: PeopleProvider | None = None) -> None:
        super().__init__(parent)
        self._people = people
        self._rows: list[_Row] = []
        self._read_only = False
        self._loading = False
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self._scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)  # the fields are the Tab stops, not their scroll area
        self._scroll.viewport().setAutoFillBackground(False)
        outer.addWidget(self._scroll)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setStyleSheet(disabled_input_css())
        self._show_empty()

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt override
        return QSize(520, 320)

    def changeEvent(self, event: QEvent) -> None:  # noqa: N802 - Qt override
        """The look of disabled inputs follows the theme (light / dark can change while the form is open)."""
        super().changeEvent(event)
        if event.type() in (QEvent.Type.PaletteChange, QEvent.Type.ApplicationPaletteChange):
            css = disabled_input_css()
            if css != self.styleSheet():
                self.setStyleSheet(css)

    # ------------------------------------------------------------------ building
    def set_fields(self, specs: Sequence[FieldSpec]) -> None:
        """Build the form from field specs (archived fields are skipped). Values are cleared; read-only is kept."""
        self._rows = []
        live = [spec for spec in specs if not spec.archived]
        if not live:
            self._show_empty()
            return
        inner = QWidget()
        inner.setAutoFillBackground(False)
        # One small grid per field (label | input, then help and error under the input) in a column. Not a QFormLayout:
        # inside a scroll area a QFormLayout with word-wrapped rows reports a height that is smaller than its rows'
        # minimum, so fixed-height editors (long text, option lists) overlapped their error line.
        column = QVBoxLayout(inner)
        column.setContentsMargins(*scrollbar_margins())
        column.setSpacing(ROW_GAP)
        built = [self._build_row(spec) for spec in live]
        label_width = min(max(width for _row, width in built), LABEL_MAX_WIDTH)
        for row, _width in built:
            row.label.setFixedWidth(label_width)
            self._rows.append(row)
            column.addWidget(row.holder)
        column.addStretch(1)  # spare height goes below the last row, never between the rows
        self._scroll.setWidget(inner)
        self.set_read_only(self._read_only)
        self._relink_tabs()

    def _show_empty(self) -> None:
        label = QLabel(t("metaform.empty"))
        label.setObjectName("muted")
        label.setWordWrap(True)
        label.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeading)
        holder = QWidget()
        QVBoxLayout(holder).addWidget(label)
        self._scroll.setWidget(holder)

    def _build_row(self, spec: FieldSpec) -> tuple[_Row, int]:
        """One field: ``(row, width its label needs on one line)``."""
        editor = make_editor(spec, self._people)
        title = t("form.required_label", label=spec.label) if spec.required else spec.label
        label = _plain_label(title)
        label.setMaximumWidth(LABEL_MAX_WIDTH)
        error = QLabel()
        error.setObjectName("error")
        error.setTextFormat(Qt.TextFormat.PlainText)  # service messages quote the (user-defined) field label
        error.setWordWrap(True)
        error.setVisible(False)
        holder = QWidget()
        grid = QGridLayout(holder)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(16)
        grid.setVerticalSpacing(3)
        grid.setColumnStretch(1, 1)
        # A one-line field is centred on its input (the label sits level with the text it names); a tall input
        # (long text, option list) keeps its label at the top.
        tall = spec.data_type in TALL_EDITORS
        side = Qt.AlignmentFlag.AlignTop if tall else Qt.AlignmentFlag.AlignVCenter
        grid.addWidget(label, 0, 0, Qt.AlignmentFlag.AlignLeading | side)
        grid.addWidget(editor.widget, 0, 1, side)
        line = 1
        for text in (spec.help, editor.note):
            if text:
                hint = _plain_label(text)
                hint.setObjectName("muted")
                grid.addWidget(hint, line, 1)
                line += 1
        grid.addWidget(error, line, 1)
        row = _Row(spec, editor, label, error, holder)
        editor.on_change = lambda r=row: self._on_edited(r)
        return row, self._one_line_width(title)

    @staticmethod
    def _one_line_width(title: str) -> int:
        """The width ``title`` needs on one line, measured with the font the style sheet gives a label (a label that
        is not styled yet reports the smaller default font, so a normal label would wrap)."""
        probe = QLabel()
        probe.setTextFormat(Qt.TextFormat.PlainText)
        probe.setText(title)
        probe.ensurePolished()
        return probe.sizeHint().width() + LABEL_SLACK

    def _relink_tabs(self) -> None:
        """Make Tab follow the field order, across composite editors (radio buttons, option lists...)."""
        previous: QWidget | None = None
        for row in self._rows:
            for widget in row.editor.focus_chain():
                if previous is not None and previous is not widget:
                    QWidget.setTabOrder(previous, widget)
                previous = widget

    # ------------------------------------------------------------------ introspection
    def fields(self) -> list[FieldSpec]:
        return [row.spec for row in self._rows]

    def keys(self) -> list[str]:
        return [row.spec.key for row in self._rows]

    def _row(self, key: str) -> _Row | None:
        return next((row for row in self._rows if row.spec.key == key), None)

    def editor(self, key: str) -> FieldEditor | None:
        row = self._row(key)
        return row.editor if row else None

    def editor_widget(self, key: str) -> QWidget | None:
        row = self._row(key)
        return row.editor.widget if row else None

    def row_label(self, key: str) -> QLabel | None:
        row = self._row(key)
        return row.label if row else None

    def error_label(self, key: str) -> QLabel | None:
        row = self._row(key)
        return row.error if row else None

    def focus_order(self) -> list[QWidget]:
        """The focusable widgets of all editors in tab order."""
        return [widget for row in self._rows for widget in row.editor.focus_chain()]

    # ------------------------------------------------------------------ values
    def set_values(self, values: Mapping[str, object]) -> None:
        """Show ``values`` ({key: value}); every field not named is emptied. Marks the values as the baseline."""
        self._loading = True
        try:
            for row in self._rows:
                row.editor.set_value(values.get(row.spec.key))
                row.initial = row.editor.value()
        finally:
            self._loading = False
        self.clear_invalid()
        self._relink_tabs()

    def apply_defaults(self) -> None:
        """Fill every field with its default (used by the type builder's preview and by new-item forms).

        A default whose option or person has been archived since is skipped, like ``worktypes.default_values`` does:
        the service would refuse to store it on a new record. The defaults become the baseline (see the module
        docstring): save ``values()`` for a new item.
        """
        defaults = {row.spec.key: self._live_default(row.spec) for row in self._rows}
        self.set_values({key: value for key, value in defaults.items() if value is not None})

    def _live_default(self, spec: FieldSpec) -> object:
        """The default of a field, minus what is no longer available (``None`` = nothing to preselect)."""
        default = spec.default
        if default is None:
            return None
        if spec.data_type == "person":
            if self._people is None:
                return default  # nobody to ask: the editor shows it as a person that is not in the list
            return default if default in {p.id for p in self._people() if not p.archived} else None
        if spec.data_type in ("choice", "multichoice"):
            keys = default if isinstance(default, tuple) else (default,)
            live = [key for key in keys if (found := spec.choice(str(key))) is not None and not found.archived]
            if spec.data_type == "choice":
                return live[0] if live else None
            return tuple(live) or None
        return default

    def values(self) -> dict[str, object]:
        """``{key: value}`` of every editable field (``None`` = empty). Resource fields are not included."""
        return {row.spec.key: row.editor.value() for row in self._rows if row.editor.editable}

    def changed_values(self) -> dict[str, object]:
        """The editable fields whose value differs from the baseline given to ``set_values``."""
        return {
            row.spec.key: row.editor.value()
            for row in self._rows
            if row.editor.editable and row.editor.value() != row.initial
        }

    def set_people_provider(self, people: PeopleProvider | None) -> None:
        self._people = people
        for row in self._rows:
            row.editor.set_people(people)

    # ------------------------------------------------------------------ validation
    def validate(self, *, mark: bool = True) -> list[tuple[str, str]]:
        """``[(key, Hebrew message)]`` for every field that breaks a rule, in field order. With ``mark`` (default)
        the messages are also shown under the fields and the first problem is scrolled into view."""
        problems = [(row.spec.key, message) for row in self._rows if (message := self._problem(row))]
        if mark:
            self.clear_invalid()
            for key, message in problems:
                self.mark_invalid(key, message, scroll=False)
            if problems:
                self._reveal(problems[0][0])
        return problems

    def _problem(self, row: _Row) -> str | None:
        if not row.editor.editable:
            return None
        if (message := row.editor.problem()) is not None:
            return message
        value = row.editor.value()
        if value is None:
            return t("metaform.err_required", field=row.spec.label) if row.spec.required else None
        if value == row.initial:
            return None  # unchanged: the rules apply to values that are set from now on
        return rule_problem(row.spec, value) or self._reference_problem(row, value)

    def _reference_problem(self, row: _Row, value: object) -> str | None:
        """Hebrew message when a changed choice / person value names something that is archived or unknown (the
        service refuses it with ``archived_ref`` / ``entity_not_found``); ``None`` otherwise."""
        spec = row.spec
        if spec.data_type in ("choice", "multichoice"):
            held = set(row.initial) if isinstance(row.initial, tuple) else {row.initial}
            chosen = value if isinstance(value, tuple) else (value,)
            found = [spec.choice(int(ref)) for ref in chosen if ref not in held]  # type: ignore[call-overload]
            bad = any(choice is None or choice.archived for choice in found)
        elif spec.data_type == "person" and self._people is not None:
            people = {person.id: person for person in self._people()}
            person = people.get(value)  # type: ignore[arg-type]
            bad = value != row.initial and (person is None or person.archived)
        else:
            return None
        return t("metaform.err_reference", field=spec.label) if bad else None

    def mark_invalid(self, key: str, message: str, *, scroll: bool = True) -> bool:
        """Show ``message`` under the field (and outline it). False when the form has no such field."""
        row = self._row(key)
        if row is None:
            return False
        row.error.setText(message)
        row.error.setVisible(True)
        row.editor.widget.setStyleSheet(self._invalid_css())
        row.editor.widget.setAccessibleDescription(message)
        if scroll:
            self._reveal(key)
        return True

    def mark_error(self, error: RMError) -> bool:
        """Show a service error under the field it names (the ``field`` parameter holds the field LABEL for the
        ``fieldvalue_*`` errors). False when it names no field of this form: show it elsewhere."""
        label = error.params.get("field")
        row = next((r for r in self._rows if r.spec.label == label), None)
        return self.mark_invalid(row.spec.key, error.user_message()) if row else False

    def clear_invalid(self, key: str | None = None) -> None:
        for row in self._rows:
            if key is None or row.spec.key == key:
                row.error.setVisible(False)
                row.error.setText("")
                row.editor.widget.setStyleSheet("")
                row.editor.widget.setAccessibleDescription("")

    def invalid_keys(self) -> list[str]:
        return [row.spec.key for row in self._rows if row.error.isVisibleTo(self)]

    @staticmethod
    def _invalid_css() -> str:
        danger = theme.current().danger
        return f"QLineEdit, QPlainTextEdit, QComboBox, QDateEdit, QScrollArea {{ border: 1px solid {danger}; }}"

    def _reveal(self, key: str) -> None:
        row = self._row(key)
        if row is not None:
            self._scroll.ensureWidgetVisible(row.editor.widget)
            row.editor.focus_widget().setFocus(Qt.FocusReason.OtherFocusReason)

    def _on_edited(self, row: _Row) -> None:
        if self._loading:
            return
        self.clear_invalid(row.spec.key)
        self.value_changed.emit(row.spec.key)

    # ------------------------------------------------------------------ read-only
    def set_read_only(self, read_only: bool) -> None:
        """Disable (True) or enable every editor. Resources stay disabled either way."""
        self._read_only = read_only
        for row in self._rows:
            row.editor.set_enabled(not read_only)

    def is_read_only(self) -> bool:
        return self._read_only
