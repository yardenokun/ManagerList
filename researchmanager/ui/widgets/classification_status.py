"""The status labels tab: labels grouped under the seven execution states, exactly one default per state.

A status label maps a user-visible name to one of the stable execution states (``constants.STATES``); the mapping
never changes after creation. The tree shows one group per state (always, even without labels) and the labels of
that state in their order. The default of each state is explicit: a "default" column with a check icon and text.
Archiving the only active label of a state is refused by the service and the refusal is shown as it is; archiving a
default label promotes the next active label of the state (the confirmation names it).
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QTreeWidgetItem

from researchmanager.core import classification
from researchmanager.core.constants import STATES
from researchmanager.i18n import t
from researchmanager.ui import icons, theme
from researchmanager.ui.editors.classification_editors import StatusLabelDialog
from researchmanager.ui.widgets.classification_common import (
    ARCHIVED_ROLE,
    ID_ROLE,
    KEY_ROLE,
    KIND_ROLE,
    KeyActions,
    TreeTab,
    archived_state_text,
    chip_icon,
    color_name,
    style_archived,
    usage_text,
)
from researchmanager.ui.widgets.classification_style import literal_html
from researchmanager.ui.widgets.page_scaffold import PageScaffold

COLUMNS = 5
DEFAULT_ROLE = Qt.ItemDataRole.UserRole + 4
STATE_ROLE = Qt.ItemDataRole.UserRole + 5
GROUP, LABEL, NOTE = "group", "label", "note"


class StatusLabelsTab(TreeTab):
    """Tree of status labels grouped by execution state."""

    def __init__(self, page: PageScaffold) -> None:
        super().__init__(
            page,
            intro=t("clsui.status.intro"),
            headers=[
                t("clsui.col.label"), t("clsui.col.default"), t("clsui.col.color"), t("clsui.col.usage"),
                t("common.status"),
            ],
            accessible_name=t("clsui.status.table"),
            empty=(t("clsui.status.empty_title"), t("clsui.status.empty_hint"), t("clsui.status.add")),
            empty_icon="progress",
        )
        self._total = 0
        # Seven short groups: they are section headers (always open), not a collapsible tree.
        self.tree.setItemsExpandable(False)
        self.tree.setRootIsDecorated(False)
        self.tree.setAlternatingRowColors(False)

        def has_label() -> bool:
            return self.selected_id() is not None

        self.add_button = self.add_action(
            t("clsui.status.add"), self.add, icon="plus", primary=True, tooltip=t("clsui.status.add_tip")
        )
        self.edit_button = self.add_action(t("common.edit"), self.edit_selected, icon="pencil", condition=has_label)
        self.default_button = self.add_action(
            t("clsui.status.set_default"), self.set_default_selected, icon="circle-check",
            tooltip=t("clsui.status.set_default_tip"), condition=self.can_set_default,
        )
        self.archive_button = self.add_action(t("common.archive"), self.toggle_archive, icon="archive", condition=has_label)
        self.actions.addStretch(1)
        self.add_move_strip(self.move, self.can_move)
        KeyActions(self.tree, on_delete=self.archive_selected, on_move=self.move)
        self.refresh()

    # ------------------------------------------------------------------ data
    def refresh(self) -> None:
        """Reload every group; selection (by id), search and collapsed groups are kept."""
        conn = self.session.conn
        keep = self.selected_id()
        keep_state = self.selected_state()
        labels = classification.list_status_labels(conn, self.show_archived.isChecked())
        self._total = len(labels)
        self.tree.blockSignals(True)
        self.tree.clear()
        for state in STATES:
            self._add_group(state, [row for row in labels if row["semantic"] == state])
        self.tree.blockSignals(False)
        self.apply_filter()
        if keep is not None:
            self.select_id(keep)
        elif keep_state is not None:
            self._select_group(keep_state)
        self.on_selection_changed()

    def _add_group(self, state: str, rows: list) -> None:
        group = QTreeWidgetItem(self.tree, [t(f"classification.state.{state}")])
        group.setData(0, KIND_ROLE, GROUP)
        group.setData(0, STATE_ROLE, state)
        group.setData(0, ID_ROLE, state)
        group.setFirstColumnSpanned(True)
        font = group.font(0)
        font.setBold(True)
        group.setFont(0, font)
        group.setBackground(0, QColor(theme.current().surface_alt))
        if not rows:
            note = QTreeWidgetItem(group, [t("clsui.status.no_labels")])
            note.setData(0, KIND_ROLE, NOTE)
            note.setFlags(Qt.ItemFlag.ItemIsEnabled)
            note.setForeground(0, QColor(theme.current().muted))
        for row in rows:
            self._add_label(group, row)

    def _add_label(self, group: QTreeWidgetItem, row) -> None:
        archived = row["archived_at"] is not None
        is_default = bool(row["is_default"]) and not archived
        item = QTreeWidgetItem(
            group,
            [
                row["name"],
                t("clsui.status.default_badge") if is_default else "",
                color_name(row["color"]),
                usage_text(self.session.conn, "status_label", row["id"]),
                archived_state_text(archived),
            ],
        )
        item.setData(0, KIND_ROLE, LABEL)
        item.setData(0, ID_ROLE, row["id"])
        item.setData(0, STATE_ROLE, row["semantic"])
        item.setData(0, ARCHIVED_ROLE, archived)
        item.setData(0, DEFAULT_ROLE, is_default)
        item.setData(0, KEY_ROLE, classification.name_key(row["name"]))
        item.setIcon(0, chip_icon(row["color"]))
        item.setToolTip(0, literal_html(row["name"]))  # a long name is cut off in the column: hovering shows it whole
        if is_default:
            item.setIcon(1, icons.icon("circle-check", size=16, color=theme.current().success))
        style_archived(item, archived, COLUMNS)

    # ------------------------------------------------------------------ search
    def apply_filter(self) -> None:
        """Show the labels matching every word of the search; groups without a match disappear."""
        words = classification.name_key(self.search.text()).split()
        visible = sum(self._visit_group(self.tree.topLevelItem(i), words) for i in range(self.tree.topLevelItemCount()))
        self.drop_hidden_selection()
        self.update_placeholder(self._total, visible)
        self.on_selection_changed()

    def _visit_group(self, group: QTreeWidgetItem, words: list[str]) -> int:
        shown = 0
        for child in (group.child(i) for i in range(group.childCount())):
            if child.data(0, KIND_ROLE) == NOTE:
                child.setHidden(bool(words))
                continue
            match = all(word in child.data(0, KEY_ROLE) for word in words)
            child.setHidden(not match)
            shown += match
        group.setHidden(bool(words) and shown == 0)
        group.setExpanded(True)
        return shown

    # ------------------------------------------------------------------ selection
    def selected_state(self) -> str | None:
        """The execution state of the selected label or group (where "add" should put a new label)."""
        item = self.current_item()
        value = item.data(0, STATE_ROLE) if item is not None else None
        return str(value) if value else None

    def _select_group(self, state: str) -> None:
        for index in range(self.tree.topLevelItemCount()):
            group = self.tree.topLevelItem(index)
            if group.data(0, STATE_ROLE) == state and not group.isHidden():
                self.tree.setCurrentItem(group)
                return

    def _selected_flag(self, role: Qt.ItemDataRole) -> bool:
        item = self.current_item()
        return bool(item is not None and self.selected_id() is not None and item.data(0, role))

    def selected_archived(self) -> bool:
        return self._selected_flag(ARCHIVED_ROLE)

    def selected_is_default(self) -> bool:
        return self._selected_flag(DEFAULT_ROLE)

    def can_set_default(self) -> bool:
        return self.selected_id() is not None and not self.selected_archived() and not self.selected_is_default()

    def on_selection_changed(self) -> None:
        self.archive_button.setText(t("common.restore") if self.selected_archived() else t("common.archive"))
        self.after_change()

    def on_item_activated(self, item: QTreeWidgetItem) -> None:
        """Enter / double click: edit (read-only: show) a label; a state group header does nothing."""
        if item.data(0, KIND_ROLE) == LABEL:
            self.edit(int(item.data(0, ID_ROLE)))

    # ------------------------------------------------------------------ actions
    def on_add_requested(self) -> None:
        self.add()

    def add(self) -> None:
        state = self.selected_state()
        dialog = self.run_dialog(lambda: StatusLabelDialog(self.session, semantic=state, parent=self))
        if dialog is not None:
            self.refresh()
            self.select_id(dialog.saved_id)

    def edit(self, label_id: int) -> None:
        dialog = self.run_dialog(
            lambda: StatusLabelDialog(self.session, label_id=label_id, read_only=self.read_only, parent=self)
        )
        if dialog is not None:
            self.refresh()
            self.select_id(label_id)

    def edit_selected(self) -> None:
        label_id = self.selected_id()
        if label_id is not None:
            self.edit(label_id)

    def set_default_selected(self) -> None:
        """Make the selected active label the default of its state (the previous default is demoted)."""
        label_id = self.selected_id()
        if label_id is not None and self.can_set_default() and not self.read_only:
            self.mutate(lambda: classification.set_default_status_label(self.session, label_id))

    def toggle_archive(self) -> None:
        if self.selected_archived():
            self.restore_selected()
        else:
            self.archive_selected()

    def _next_default_name(self, item: QTreeWidgetItem) -> str | None:
        """The name of the label the service promotes when *item* (a default) is archived: the first other active
        label of the state in list order."""
        group = item.parent()
        for sibling in (group.child(i) for i in range(group.childCount())):
            if sibling is not item and sibling.data(0, KIND_ROLE) == LABEL and not sibling.data(0, ARCHIVED_ROLE):
                return sibling.text(0)
        return None

    def archive_selected(self) -> None:
        """Delete key / archive button. The service refuses the only active label of a state; that is shown."""
        item = self.current_item()
        label_id = self.selected_id()
        if item is None or label_id is None or self.selected_archived() or self.read_only:
            return
        text = t("clsui.status.archive_confirm", name=item.text(0), usage=item.text(3))
        successor = self._next_default_name(item) if self.selected_is_default() else None
        if successor is not None:
            text += "\n\n" + t("clsui.status.default_moves", name=successor)
        if self.confirm_archive(text):
            self.mutate(lambda: classification.archive_status_label(self.session, label_id))

    def restore_selected(self) -> None:
        label_id = self.selected_id()
        if label_id is not None and self.selected_archived() and not self.read_only:
            self.mutate(lambda: classification.restore_status_label(self.session, label_id))

    # ------------------------------------------------------------------ ordering
    def _active_peers(self, item: QTreeWidgetItem) -> list[QTreeWidgetItem]:
        group = item.parent()
        return [
            child
            for child in (group.child(i) for i in range(group.childCount()))
            if child.data(0, KIND_ROLE) == LABEL and not child.data(0, ARCHIVED_ROLE)
        ]

    def can_move(self, direction: str) -> bool:
        """True when the selected active label has an active label of the same state to swap with."""
        item = self.current_item()
        if item is None or self.selected_id() is None or self.selected_archived():
            return False
        peers = self._active_peers(item)
        index = peers.index(item)
        return index > 0 if direction == classification.UP else index < len(peers) - 1

    def move(self, direction: str) -> None:
        label_id = self.selected_id()
        if label_id is None or self.read_only or not self.can_move(direction):
            return
        self.mutate(lambda: classification.move_status_label(self.session, label_id, direction))

    # ------------------------------------------------------------------ context menu
    def menu_entries(self, item: QTreeWidgetItem | None) -> list:
        """Context-menu entries ``(label, callback, enabled)``."""
        writable = not self.read_only
        if item is None or item.data(0, KIND_ROLE) != LABEL:
            return [(t("clsui.status.add"), self.add, writable)]
        label_id = int(item.data(0, ID_ROLE))
        archived = bool(item.data(0, ARCHIVED_ROLE))
        entries: list = [(t("common.edit") if writable else t("clsui.view"), lambda: self.edit(label_id), True)]
        if not archived:
            entries.append((t("clsui.status.set_default"), self.set_default_selected, writable and self.can_set_default()))
            entries += [
                None,
                (t("clsui.move_up"), lambda: self.move(classification.UP), writable and self.can_move(classification.UP)),
                (
                    t("clsui.move_down"),
                    lambda: self.move(classification.DOWN),
                    writable and self.can_move(classification.DOWN),
                ),
            ]
        entries.append(None)
        if archived:
            entries.append((t("common.restore"), self.restore_selected, writable))
        else:
            entries.append((t("common.archive"), self.archive_selected, writable))
        return entries
