"""Editor dialogs of the classification page (all ``FormDialog`` subclasses).

* ``NamedItemDialog``  - a category, tag or priority: name* and colour.
* ``SubjectDialog``    - a subject: name* and the parent subject (chosen through ``ParentChooserDialog``).
* ``StatusLabelDialog``- a status label: name*, execution state (fixed after creation), colour, default.
* ``ParentChooserDialog`` - pick the parent of a subject; in ``commit`` mode it also performs the move.

All of them show the service's refusal inline (``RMError.user_message()``), ask before discarding edits, and open
read-only (inputs disabled, Close only) in a read-only session. Compound saves (rename + move, rename + make
default) run in one transaction, so a refusal midway leaves nothing half-saved.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QCheckBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QWidget,
)

from researchmanager.core import classification
from researchmanager.core.constants import STATES
from researchmanager.core.workspace import WorkspaceSession
from researchmanager.database.connection import tx
from researchmanager.errors import ValidationError
from researchmanager.i18n import t
from researchmanager.ui import theme
from researchmanager.ui.dialogs import StartLabel
from researchmanager.ui.widgets.classification_style import CONTROL_HEIGHT, checkbox_css
from researchmanager.ui.widgets.forms import FormDialog
from researchmanager.ui.widgets.pickers import ChoiceCombo
from researchmanager.ui.widgets.swatches import ColorSwatchPicker

PARENT_ROLE = Qt.ItemDataRole.UserRole
FORBIDDEN_ROLE = Qt.ItemDataRole.UserRole + 1


@dataclass(frozen=True)
class NamedKind:
    """The service functions behind one kind of named, coloured item (``key`` also names its catalog texts)."""

    key: str
    table: str
    create: Callable[..., int]
    update: Callable[[WorkspaceSession, int, Mapping[str, object]], bool]
    get: Callable[[sqlite3.Connection, int], sqlite3.Row | None]


NAMED_KINDS: dict[str, NamedKind] = {
    "category": NamedKind(
        "category", "category", classification.create_category, classification.update_category,
        classification.get_category,
    ),
    "tag": NamedKind("tag", "tag", classification.create_tag, classification.update_tag, classification.get_tag),
    "priority": NamedKind(
        "priority", "priority_level", classification.create_priority, classification.update_priority,
        classification.get_priority,
    ),
}


def _load(conn: sqlite3.Connection, getter: Callable[[sqlite3.Connection, int], sqlite3.Row | None], table: str,
          row_id: int | None) -> sqlite3.Row | None:
    """The stored row being edited (None for a new item); a vanished one is ``entity_not_found``."""
    if row_id is None:
        return None
    row = getter(conn, row_id)
    if row is None:
        raise ValidationError("entity_not_found", entity=table, id=row_id)
    return row


def _name_edit(row: sqlite3.Row | None) -> QLineEdit:
    edit = QLineEdit(row["name"] if row is not None else "")
    edit.setAccessibleName(t("common.name"))
    return edit


# ------------------------------------------------------------------------------------------------ named items


class NamedItemDialog(FormDialog):
    """Add or edit a category, tag or priority level. ``saved_id`` holds the row's id after a successful save."""

    def __init__(
        self,
        session: WorkspaceSession,
        kind: str,
        *,
        item_id: int | None = None,
        read_only: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        self.kind = NAMED_KINDS[kind]
        self.session = session
        self.item_id = item_id
        self.saved_id: int | None = None
        read_only = read_only or session.read_only
        row = _load(session.conn, self.kind.get, self.kind.table, item_id)
        title_key = "new_title" if row is None else ("view_title" if read_only else "edit_title")
        super().__init__(t(f"clsui.{kind}.{title_key}"), parent=parent, read_only=read_only, min_width=460)
        self.name_edit = self.add_row(t("common.name"), _name_edit(row), required=True)
        self.color_picker = ColorSwatchPicker()
        self.add_row(t("clsui.col.color"), self.color_picker)
        self.color_picker.set_value(row["color"] if row is not None else None)
        self.name_edit.setFocus()
        self.mark_clean()

    def perform_save(self) -> None:
        name, color = self.name_edit.text(), self.color_picker.value()
        if self.item_id is None:
            self.saved_id = self.kind.create(self.session, name, color=color)
        else:
            self.kind.update(self.session, self.item_id, {"name": name, "color": color})
            self.saved_id = self.item_id


# ------------------------------------------------------------------------------------------------ parent chooser


def _forbidden_ids(conn: sqlite3.Connection, subject_id: int | None) -> set[int]:
    """The subject and its whole subtree: they cannot become its parent (the service refuses it; the list greys them)."""
    if subject_id is None:
        return set()
    found: set[int] = set()

    def walk(nodes: list[classification.SubjectNode], inside: bool) -> None:
        for node in nodes:
            here = inside or node.id == subject_id
            if here:
                found.add(node.id)
            walk(list(node.children), here)

    walk(classification.subject_tree(conn), False)
    return found


class ParentChooserDialog(FormDialog):
    """Choose the parent of a subject from the tree of active subjects (or "no parent": a top-level subject).

    With ``commit`` (and a ``subject_id``) saving moves the subject through ``reparent_subject``: the service's
    cycle / depth / duplicate refusals appear inline. Without it the dialog only reports the choice
    (``chosen_parent_id``) and the caller's own save performs - and checks - the move.
    """

    def __init__(
        self,
        session: WorkspaceSession,
        *,
        subject_id: int | None = None,
        current_parent_id: int | None = None,
        commit: bool = True,
        read_only: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        self.session = session
        self.subject_id = subject_id
        self.commit = commit and subject_id is not None
        self.moved = False
        read_only = read_only or session.read_only
        subject = _load(session.conn, classification.get_subject, "subject", subject_id)
        # No ``intro=``: FormDialog's intro label guesses its text format, and this text carries a subject's name.
        super().__init__(t("clsui.subject.choose_parent_title"), parent=parent, read_only=read_only, min_width=480)
        if self.commit and subject is not None:
            self._add_intro(t("clsui.subject.move_intro", name=subject["name"]))
        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        self.tree.setMinimumHeight(260)
        self.tree.setAccessibleName(t("clsui.subject.choose_parent_title"))
        self.tree.setStyleSheet("QTreeView::item { padding: 4px 6px; }")
        self._forbidden = _forbidden_ids(session.conn, subject_id)
        root = QTreeWidgetItem([t("clsui.subject.no_parent")])
        root.setData(0, PARENT_ROLE, None)
        self.tree.addTopLevelItem(root)
        self._by_id: dict[int | None, QTreeWidgetItem] = {None: root}
        for node in classification.subject_tree(session.conn):
            self._add_node(root, node)
        self._add_kept_parent(current_parent_id)
        self.tree.expandAll()
        self.tree.setCurrentItem(self._by_id.get(current_parent_id, root))
        self.add_widget(self.tree)
        self.track(self.tree)
        self.tree.currentItemChanged.connect(lambda *_args: self._mark_dirty())
        self.tree.setFocus()  # the list is the only input: arrow keys work as soon as the dialog opens
        self.mark_clean()

    def _add_intro(self, text: str) -> None:
        """The explanation above the list, shown literally (the subject's name may look like markup)."""
        label = QLabel(text)
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setObjectName("muted")
        label.setWordWrap(True)
        self.layout().insertWidget(0, label)

    def _add_kept_parent(self, parent_id: int | None) -> None:
        """An archived current parent is not among the choosable subjects, yet pressing OK without touching the
        list must not silently turn the subject into a top-level one: it gets its own row, chosen at the start."""
        if parent_id is None or parent_id in self._by_id:
            return
        row = classification.get_subject(self.session.conn, parent_id)
        if row is None:
            return
        path = classification.subject_path_text(self.session.conn, parent_id)
        item = QTreeWidgetItem([t("clsui.subject.keep_parent", path=path)])
        item.setData(0, PARENT_ROLE, parent_id)
        item.setForeground(0, QColor(theme.current().muted))
        item.setToolTip(0, t("clsui.subject.keep_parent_tip"))
        self.tree.insertTopLevelItem(0, item)
        self._by_id[parent_id] = item

    def _add_node(self, parent_item: QTreeWidgetItem, node: classification.SubjectNode) -> None:
        item = QTreeWidgetItem(parent_item, [node.name])
        item.setData(0, PARENT_ROLE, node.id)
        if node.id in self._forbidden:
            self._mark_forbidden(item, node.name)
        self._by_id[node.id] = item
        for child in node.children:
            self._add_node(item, child)

    @staticmethod
    def _mark_forbidden(item: QTreeWidgetItem, name: str) -> None:
        """The subject itself and its subtree cannot become its parent. Greying alone would be a cue by colour
        only, so the row is also disabled, says so in words and carries an accessible description."""
        tip = t("clsui.subject.forbidden_tip")
        item.setText(0, t("clsui.subject.forbidden_row", name=name))
        item.setForeground(0, QColor(theme.current().muted))
        item.setToolTip(0, tip)
        item.setData(0, Qt.ItemDataRole.AccessibleDescriptionRole, tip)
        item.setData(0, FORBIDDEN_ROLE, True)
        item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEnabled)

    def chosen_parent_id(self) -> int | None:
        """The selected parent subject's id (``None``: a top-level subject)."""
        item = self.tree.currentItem()
        return None if item is None else item.data(0, PARENT_ROLE)

    def validate(self) -> str | None:
        return None if self.tree.currentItem() is not None else t("clsui.subject.choose_required")

    def perform_save(self) -> None:
        if self.commit and self.subject_id is not None:
            self.moved = classification.reparent_subject(self.session, self.subject_id, self.chosen_parent_id())


# ------------------------------------------------------------------------------------------------ subjects


class SubjectDialog(FormDialog):
    """Add or edit a subject. ``saved_id`` holds its id after a successful save.

    Editing may rename and move in one go (one transaction: a refused move also undoes the rename).
    """

    def __init__(
        self,
        session: WorkspaceSession,
        *,
        subject_id: int | None = None,
        parent_id: int | None = None,
        read_only: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        self.session = session
        self.subject_id = subject_id
        self.saved_id: int | None = None
        read_only = read_only or session.read_only
        row = _load(session.conn, classification.get_subject, "subject", subject_id)
        self.parent_id: int | None = row["parent_id"] if row is not None else parent_id
        title_key = "new_title" if row is None else ("view_title" if read_only else "edit_title")
        super().__init__(t(f"clsui.subject.{title_key}"), parent=parent, read_only=read_only, min_width=480)
        self.name_edit = self.add_row(t("common.name"), _name_edit(row), required=True)
        self.parent_label = StartLabel()
        self.parent_label.setTextFormat(Qt.TextFormat.PlainText)  # a subject's name may look like markup
        self.parent_label.setWordWrap(True)
        self.choose_button = QPushButton(t("common.browse"))
        self.choose_button.setToolTip(t("clsui.subject.choose_parent_title"))
        self.choose_button.clicked.connect(self.choose_parent)
        holder = QWidget()
        layout = QHBoxLayout(holder)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.parent_label, 1)
        layout.addWidget(self.choose_button)
        self.add_row(t("clsui.subject.parent_label"), holder)
        self.choose_button.setEnabled(not read_only)
        self._show_parent()
        self.name_edit.setFocus()
        self.mark_clean()

    def _show_parent(self) -> None:
        text = (
            t("clsui.subject.no_parent")
            if self.parent_id is None
            else classification.subject_path_text(self.session.conn, self.parent_id)
        )
        self.parent_label.setText(text)

    def choose_parent(self) -> None:
        """Open the parent chooser (choice only - this dialog's own save performs the move)."""
        chooser = ParentChooserDialog(
            self.session, subject_id=self.subject_id, current_parent_id=self.parent_id, commit=False, parent=self,
        )
        accepted = bool(chooser.exec())
        chosen = chooser.chosen_parent_id()
        chooser.deleteLater()
        if accepted and chosen != self.parent_id:
            self.parent_id = chosen
            self._show_parent()
            self._mark_dirty()

    def perform_save(self) -> None:
        name = self.name_edit.text()
        if self.subject_id is None:
            self.saved_id = classification.create_subject(self.session, name, parent_id=self.parent_id)
            return
        with tx(self.session.conn):  # rename first: it is the likelier way out of a name clash in the new place
            classification.update_subject(self.session, self.subject_id, {"name": name})
            classification.reparent_subject(self.session, self.subject_id, self.parent_id)
        self.saved_id = self.subject_id


# ------------------------------------------------------------------------------------------------ status labels


class StatusLabelDialog(FormDialog):
    """Add or edit a status label. The execution state is chosen once: it never changes afterwards.

    The default checkbox is explicit about what will happen: forced on for the first label of a state, locked on
    for the current default (a default is replaced by making another label the default), off for archived ones.
    """

    def __init__(
        self,
        session: WorkspaceSession,
        *,
        label_id: int | None = None,
        semantic: str | None = None,
        read_only: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        self.session = session
        self.label_id = label_id
        self.saved_id: int | None = None
        read_only = read_only or session.read_only
        self.row = _load(session.conn, classification.get_status_label, "status_label", label_id)
        title_key = "new_title" if self.row is None else ("view_title" if read_only else "edit_title")
        super().__init__(t(f"clsui.status.{title_key}"), parent=parent, read_only=read_only, min_width=500)
        self.name_edit = self.add_row(t("common.name"), _name_edit(self.row), required=True)
        self.state_combo = ChoiceCombo()
        self.state_combo.setAccessibleName(t("clsui.status.col_state"))  # the row's hint hides the combo from its label
        self.state_combo.set_items([(t(f"classification.state.{state}"), state) for state in STATES])
        self.add_row(t("clsui.status.col_state"), self.state_combo, hint=t("clsui.status.state_locked_hint"))
        self.color_picker = ColorSwatchPicker()
        self.add_row(t("clsui.col.color"), self.color_picker)
        self.default_box = QCheckBox(t("clsui.status.make_default"))
        self.default_box.setMinimumHeight(CONTROL_HEIGHT)
        self.default_box.setStyleSheet(checkbox_css(theme.current()))
        self.default_hint = QLabel()
        self.default_hint.setTextFormat(Qt.TextFormat.PlainText)  # it names another label, which may look like markup
        self.default_hint.setObjectName("muted")
        self.default_hint.setWordWrap(True)
        self._wants_default = False
        self.add_row(t("clsui.col.default"), self.default_box)
        self.form.addRow("", self.default_hint)
        if self.row is not None:
            self.state_combo.set_value(self.row["semantic"])
            self.state_combo.setEnabled(False)
            self.color_picker.set_value(self.row["color"])
        elif semantic in STATES:
            self.state_combo.set_value(semantic)
        self.state_combo.value_changed.connect(lambda _value: self._sync_default())
        self.default_box.toggled.connect(self._on_default_toggled)
        self._sync_default()
        self.name_edit.setFocus()
        self.mark_clean()

    # ------------------------------------------------------------------ the default checkbox
    def _default_rule(self) -> tuple[bool, bool, str]:
        """``(checked, enabled, hint)`` for the default checkbox in the current situation."""
        if self.row is not None and self.row["archived_at"] is not None:
            return False, False, t("clsui.status.default_archived")
        if self.row is not None and self.row["is_default"]:
            return True, False, t("clsui.status.default_is_current")
        current = classification.default_status_label(self.session.conn, str(self.state_combo.value()))
        if current is None:
            return True, False, t("clsui.status.default_first")
        return self._wants_default, True, t("clsui.status.current_default", name=current["name"])

    def _sync_default(self) -> None:
        checked, enabled, hint = self._default_rule()
        self.default_box.blockSignals(True)
        self.default_box.setChecked(checked)
        self.default_box.blockSignals(False)
        self.default_box.setEnabled(enabled and not self.read_only)
        self.default_hint.setText(hint)

    def _on_default_toggled(self, checked: bool) -> None:
        if self.default_box.isEnabled():
            self._wants_default = checked

    # ------------------------------------------------------------------ saving
    def perform_save(self) -> None:
        name, color = self.name_edit.text(), self.color_picker.value()
        make_default = self.default_box.isChecked()
        if self.label_id is None:
            self.saved_id = classification.create_status_label(
                self.session, name, str(self.state_combo.value()), color=color, is_default=make_default,
            )
            return
        with tx(self.session.conn):
            classification.update_status_label(self.session, self.label_id, {"name": name, "color": color})
            if make_default and self.default_box.isEnabled():
                classification.set_default_status_label(self.session, self.label_id)
        self.saved_id = self.label_id
