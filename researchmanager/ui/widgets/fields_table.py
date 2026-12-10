"""FieldsEditor: the ordered custom fields of ONE work type, with add / edit / archive / restore / reorder.

It is the field half of the type builder (the page assembles it with the type's own dialog and a MetadataForm
preview). It reads through ``core.worktypes.describe_fields`` and writes only through the service: ``reorder_fields``,
``archive_field``, ``restore_field`` and, via ``FieldDialog``, ``create_field`` / ``update_field`` / the choice calls.

* Order is the field order of every generated form: "up" / "down" call ``reorder_fields`` with the live fields.
* Archived fields are hidden until "הצגת בארכיון" is ticked; they are dimmed, listed after the live ones and can be
  restored (placed last). A field is never deleted: its stored values stay readable.
* In a read-only session, or for an archived type, every mutating control is disabled and "edit" opens the field in
  view-only mode. The service refuses writes there as well.
* ``changed`` is emitted after every successful change so the host can refresh its preview.
* Only the label column stretches; the others have fixed widths. A column sized to its contents is measured again
  after every inserted cell, which made a refresh quadratic in the number of fields (500 fields froze the window for
  many seconds on every add, move or archive). A cell that is too narrow for its text has the whole text as tooltip.
"""

from __future__ import annotations

import html
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from PySide6.QtCore import QPoint, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QStackedLayout,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from researchmanager.core import worktypes as wt
from researchmanager.core.workspace import WorkspaceSession
from researchmanager.core.worktypes import FieldSpec
from researchmanager.errors import RMError
from researchmanager.i18n import t
from researchmanager.ui import dialogs, icons, theme
from researchmanager.ui.editors.field_dialog import FieldDialog
from researchmanager.ui.widgets.empty_state import EmptyState
from researchmanager.ui.widgets.entity_table import Column, EntityView, build_menu
from researchmanager.ui.widgets.metadata_form import PeopleProvider
from researchmanager.ui.widgets.metadata_inputs import ensure_hit_target

TYPE_WIDTH, UNIT_WIDTH, REQUIRED_WIDTH, CHOICES_WIDTH, STATUS_WIDTH = 120, 90, 76, 92, 92


def _decorate(row: Mapping[str, Any], item: QTableWidgetItem) -> None:
    """Every cell: its full text as tooltip (labels and units are user text, a narrow column elides them). Archived
    fields are dimmed (and say "בארכיון" in the status column: colour is never the only signal)."""
    if item.text():
        item.setToolTip(item.text())
    if row["archived"]:
        item.setForeground(QBrush(QColor(theme.current().muted)))


def _box_safe(text: str) -> str:
    """User-defined text for a message box. Qt shows text that looks like HTML as rich text, so a name that contains
    a tag (``<img src=...>``) would be interpreted - and an image tag would even make Qt load the path it names. A
    name with an angle bracket is escaped (``&lt;`` also makes Qt treat the sentence as rich text, so it displays as
    typed); any other name is left alone, as the box then shows it literally."""
    return html.escape(text, quote=False) if "<" in text else text


def _required_text(value: object, _row: Mapping[str, Any]) -> str:
    return t("fieldsed.required_yes") if value else ""


class FieldsEditor(QWidget):
    """Table of one type's custom fields plus the buttons that change them. See the module docstring."""

    changed = Signal()
    current_field_changed = Signal(object)  # field id or None

    def __init__(
        self,
        session: WorkspaceSession,
        work_type_id: int | None = None,
        parent: QWidget | None = None,
        *,
        people: PeopleProvider | None = None,
    ) -> None:
        super().__init__(parent)
        self.session = session
        self.work_type_id: int | None = None
        self._people = people
        self._specs: dict[int, FieldSpec] = {}
        self._type_archived = False
        self._build()
        self.set_work_type(work_type_id)

    # ------------------------------------------------------------------ construction
    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(8)
        root.addLayout(self._build_toolbar())
        options = QHBoxLayout()
        self.archived_box = QCheckBox(t("fieldsed.show_archived"))
        ensure_hit_target(self.archived_box)
        self.archived_box.toggled.connect(lambda _checked: self.refresh())
        options.addWidget(self.archived_box)
        options.addStretch(1)
        root.addLayout(options)
        self.note_label = QLabel()
        self.note_label.setObjectName("muted")
        self.note_label.setWordWrap(True)
        root.addWidget(self.note_label)
        self.view = EntityView(
            [
                Column("label", t("fieldsed.col_label"), stretch=True, decorate=_decorate),
                Column("type", t("fieldsed.col_type"), width=TYPE_WIDTH, decorate=_decorate),
                Column("unit", t("fieldsed.col_unit"), kind="ltr", width=UNIT_WIDTH, decorate=_decorate),
                Column(
                    "required", t("fieldsed.col_required"), width=REQUIRED_WIDTH, formatter=_required_text,
                    decorate=_decorate,
                ),
                Column("choices", t("fieldsed.col_choices"), kind="number", width=CHOICES_WIDTH, decorate=_decorate),
                Column("status", t("fieldsed.col_status"), width=STATUS_WIDTH, decorate=_decorate),
            ],
            empty_title=t("fieldsed.empty_title"),
            empty_hint=t("fieldsed.empty_hint"),
            empty_action=t("fieldsed.add"),
            accessible_name=t("fieldsed.table_name"),
            empty_icon="list-details",
        )
        header = self.view.table.horizontalHeader()
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeading | Qt.AlignmentFlag.AlignVCenter)
        header.setSectionsClickable(False)  # the order IS the field order: sorting by a column would misrepresent it
        header.setSortIndicatorShown(False)
        self.view.row_activated.connect(lambda _id: self.edit_selected())
        self.view.current_id_changed.connect(self._on_selection)
        self.view.context_requested.connect(self._on_context)
        self.view.empty_action_clicked.connect(self.add_field)
        self.no_type = EmptyState(t("fieldsed.no_type_title"), t("fieldsed.no_type_hint"), icon_name="list-details")
        self._stack_host = QWidget()
        self._stack = QStackedLayout(self._stack_host)
        self._stack.setContentsMargins(0, 0, 0, 0)
        self._stack.addWidget(self.view)
        self._stack.addWidget(self.no_type)
        root.addWidget(self._stack_host, 1)
        self._install_shortcuts()

    def _build_toolbar(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(8)
        self.add_button = self._button(row, "fieldsed.add", "plus", self.add_field, primary=True)
        self.edit_button = self._button(row, "common.edit", "pencil", self.edit_selected)
        self.archive_button = self._button(row, "common.archive", "archive", self.archive_selected)
        self.restore_button = self._button(row, "common.restore", "restore", self.restore_selected)
        self.up_button = self._button(row, "fieldsed.move_up", "arrow-up", lambda: self.move_selected(-1), icon_only=True)
        self.down_button = self._button(row, "fieldsed.move_down", "arrow-down", lambda: self.move_selected(1), icon_only=True)
        row.addStretch(1)
        return row

    def _button(
        self, row: QHBoxLayout, key: str, icon: str, slot: Callable[[], None], *, primary: bool = False,
        icon_only: bool = False,
    ) -> QPushButton:  # fmt: skip
        button = QPushButton("" if icon_only else t(key))
        on_accent = theme.current().accent_text if primary else None  # legible on the primary button in both themes
        button.setIcon(icons.icon(icon, size=18, color=on_accent, active=on_accent))
        button.setAutoDefault(False)
        if icon_only:
            button.setToolTip(t(key))
            button.setAccessibleName(t(key))
            button.setFixedWidth(42)
        if primary:
            button.setObjectName("primary")
        button.clicked.connect(lambda _checked=False: slot())
        row.addWidget(button)
        return button

    def _install_shortcuts(self) -> None:
        table = self.view.table
        for sequence, slot in (
            (QKeySequence(Qt.Key.Key_Delete), self.archive_selected),
            (QKeySequence(Qt.Modifier.ALT | Qt.Key.Key_Up), lambda: self.move_selected(-1)),
            (QKeySequence(Qt.Modifier.ALT | Qt.Key.Key_Down), lambda: self.move_selected(1)),
        ):
            shortcut = QShortcut(sequence, table)
            shortcut.setContext(Qt.ShortcutContext.WidgetShortcut)
            shortcut.activated.connect(slot)

    # ------------------------------------------------------------------ data
    def set_work_type(self, work_type_id: int | None) -> None:
        """Show the fields of another type (``None`` clears the editor)."""
        self.work_type_id = work_type_id
        self.refresh()

    def refresh(self, select: int | None = None) -> None:
        """Reload from the database (keeps the selection by id unless ``select`` names another field)."""
        self._specs = {}
        specs: list[FieldSpec] = []
        self._type_archived = False
        if self.work_type_id is not None:
            try:
                row = wt.get_work_type(self.session.conn, self.work_type_id)
                self._type_archived = row["archived_at"] is not None
                specs = wt.describe_fields(self.session.conn, self.work_type_id, self.archived_box.isChecked())
            except RMError:
                self.work_type_id = None  # the type is gone: nothing to show
        self._specs = {spec.id: spec for spec in specs}
        self.view.set_rows(self._row(spec) for spec in specs)
        self.view.table.horizontalHeader().setSortIndicatorShown(False)  # set_rows re-enables sorting: keep the order
        if select is not None:
            self.view.select_id(select)
        self._stack.setCurrentWidget(self.view if self.work_type_id is not None else self.no_type)
        self._refresh_buttons()

    @staticmethod
    def _row(spec: FieldSpec) -> dict[str, Any]:
        live_choices = sum(1 for choice in spec.choices if not choice.archived)
        return {
            "id": spec.id,
            "label": spec.label,
            "type": spec.type_label,
            "unit": spec.unit,
            "required": spec.required,
            "choices": live_choices if spec.data_type in ("choice", "multichoice") else None,
            "status": t("fieldsed.status_archived") if spec.archived else t("fieldsed.status_live"),
            "archived": spec.archived,
        }

    def current_field_id(self) -> int | None:
        return self.view.current_id()

    def current_spec(self) -> FieldSpec | None:
        field_id = self.current_field_id()
        return self._specs.get(field_id) if field_id is not None else None

    def select_field(self, field_id: int) -> bool:
        return self.view.select_id(field_id)

    def field_ids(self) -> list[int]:
        """The shown fields in table order (live ones in field order, then archived ones when shown)."""
        return self.view.table.ids(visible_only=False)

    def _live_ids(self) -> list[int]:
        return [spec.id for spec in self._specs.values() if not spec.archived]

    # ------------------------------------------------------------------ state
    @property
    def editable(self) -> bool:
        """True when fields may be changed: a writable session and a live type."""
        return self.work_type_id is not None and not self.session.read_only and not self._type_archived

    def _on_selection(self, field_id: object) -> None:
        self._refresh_buttons()
        self.current_field_changed.emit(field_id)

    def _refresh_buttons(self) -> None:
        spec = self.current_spec()
        editable = self.editable
        live = self._live_ids()
        position = live.index(spec.id) if spec is not None and not spec.archived else -1
        archived_selected = spec is not None and spec.archived
        self.add_button.setEnabled(editable)
        self.view.set_empty_action_enabled(editable)
        self.edit_button.setText(t("common.edit") if editable else t("fieldsed.view"))
        self.edit_button.setEnabled(spec is not None)
        self.archive_button.setVisible(not archived_selected)
        self.archive_button.setEnabled(editable and spec is not None and not spec.archived)
        self.restore_button.setVisible(archived_selected)
        self.restore_button.setEnabled(editable and archived_selected)
        self.up_button.setEnabled(editable and position > 0)
        self.down_button.setEnabled(editable and 0 <= position < len(live) - 1)
        self.archived_box.setEnabled(self.work_type_id is not None)
        self._set_blocked_hint()

    def _set_blocked_hint(self) -> None:
        """Explain why the mutating controls are disabled (tooltip on each, and a line above the table)."""
        if self.work_type_id is None or self.editable:
            reason = ""
        elif self.session.read_only:
            reason = t("widgets.read_only_tooltip")
        else:
            reason = t("fieldsed.type_archived")
        self.note_label.setText(reason)
        self.note_label.setVisible(bool(reason))
        for button in (self.add_button, self.archive_button, self.restore_button, self.up_button, self.down_button):
            button.setToolTip(reason if reason else self._base_tooltip(button))

    def _base_tooltip(self, button: QPushButton) -> str:
        return t("fieldsed.move_up") if button is self.up_button else t("fieldsed.move_down") if button is self.down_button else ""

    # ------------------------------------------------------------------ actions
    def add_field(self) -> None:
        if self.editable:
            self._open_dialog(None)

    def edit_selected(self) -> None:
        field_id = self.current_field_id()
        if field_id is not None:
            self._open_dialog(field_id)

    def _open_dialog(self, field_id: int | None) -> None:
        try:
            dialog = FieldDialog(self.session, int(self.work_type_id), field_id=field_id, people=self._people, parent=self)  # type: ignore[arg-type]
        except RMError as error:
            dialogs.show_error(self, error)
            self.refresh()
            return
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.refresh(select=dialog.saved_field_id)
            self.changed.emit()

    def archive_selected(self) -> None:
        spec = self.current_spec()
        if spec is None or spec.archived or not self.editable:
            return
        if not dialogs.confirm(
            self, t("fieldsed.archive_confirm", label=_box_safe(spec.label)), title=t("fieldsed.archive_title"),
            yes=t("common.archive"), no=t("common.cancel"),
        ):  # fmt: skip
            return
        self._run(lambda: wt.archive_field(self.session, spec.id), select=spec.id)

    def restore_selected(self) -> None:
        spec = self.current_spec()
        if spec is None or not spec.archived or not self.editable:
            return
        self._run(lambda: wt.restore_field(self.session, spec.id), select=spec.id)

    def move_selected(self, delta: int) -> None:
        """Move the selected live field up (-1) or down (+1) in the field order."""
        spec = self.current_spec()
        live = self._live_ids()
        if spec is None or spec.archived or not self.editable or spec.id not in live:
            return
        target = live.index(spec.id) + delta
        if not 0 <= target < len(live):
            return
        order = list(live)
        order[target], order[live.index(spec.id)] = order[live.index(spec.id)], order[target]
        self._run(lambda: wt.reorder_fields(self.session, int(self.work_type_id), order), select=spec.id)  # type: ignore[arg-type]

    def _run(self, action: Callable[[], None], *, select: int | None) -> None:
        """Run a service call; show its refusal in Hebrew, then refresh either way and tell the host."""
        try:
            action()
        except RMError as error:
            dialogs.show_error(self, error)
            self.refresh(select=select)
            return
        self.refresh(select=select)
        self.changed.emit()

    # ------------------------------------------------------------------ context menu
    def context_entries(self, field_id: int | None) -> Sequence[tuple[str, Callable[[], None], bool] | None]:
        """The context menu for a row (``None`` = empty area): label, callback, enabled."""
        spec = self._specs.get(field_id) if field_id is not None else None
        editable = self.editable
        entries: list[tuple[str, Callable[[], None], bool] | None] = [(t("fieldsed.add"), self.add_field, editable)]
        if spec is None:
            return entries
        live = self._live_ids()
        position = live.index(spec.id) if not spec.archived else -1
        entries += [
            None,
            (t("common.edit") if editable else t("fieldsed.view"), self.edit_selected, True),
            (
                (t("common.restore"), self.restore_selected, editable)
                if spec.archived
                else (t("common.archive"), self.archive_selected, editable)
            ),
            None,
            (t("fieldsed.move_up"), lambda: self.move_selected(-1), editable and position > 0),
            (t("fieldsed.move_down"), lambda: self.move_selected(1), editable and 0 <= position < len(live) - 1),
        ]
        return entries

    def _on_context(self, field_id: object, pos: QPoint) -> None:
        build_menu(self, self.context_entries(field_id if isinstance(field_id, int) else None)).exec(pos)
