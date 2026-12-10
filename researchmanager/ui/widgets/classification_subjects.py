"""The subjects tab: a tree with nesting, move-to-another-parent and sibling ordering.

* The tree is rebuilt from ``classification.subject_tree`` on every refresh. What the user collapsed is remembered
  by subject id (``_collapsed``), so the expand state and the selection survive every refresh; new subjects start
  expanded. A search shows matching subjects together with the ancestors that lead to them.
* Archiving a subject archives its active subtree (the confirmation says how many); restoring brings back only the
  subject itself and needs a live parent - the service's refusals are shown as they are.
* Moving to another parent (cycle / depth / duplicate checks) happens in ``ParentChooserDialog``; reordering among
  siblings uses ``move_subject`` (buttons or Alt+Up / Alt+Down).
"""

from __future__ import annotations

from PySide6.QtWidgets import QTreeWidgetItem

from researchmanager.core import classification
from researchmanager.i18n import t
from researchmanager.ui.editors.classification_editors import ParentChooserDialog, SubjectDialog
from researchmanager.ui.widgets.classification_common import (
    ARCHIVED_ROLE,
    ID_ROLE,
    KEY_ROLE,
    KeyActions,
    TreeTab,
    archived_state_text,
    style_archived,
    usage_text,
)
from researchmanager.ui.widgets.classification_style import literal_html
from researchmanager.ui.widgets.page_scaffold import PageScaffold

COLUMNS = 3


def child_items(item: QTreeWidgetItem) -> list[QTreeWidgetItem]:
    return [item.child(i) for i in range(item.childCount())]


class SubjectsTab(TreeTab):
    """Tree of subjects (roots, sub-subjects ...) with add root / add child / edit / move / archive."""

    def __init__(self, page: PageScaffold) -> None:
        super().__init__(
            page,
            intro=t("clsui.subject.intro"),
            headers=[t("clsui.col.subject"), t("clsui.col.usage"), t("common.status")],
            accessible_name=t("clsui.subject.table"),
            empty=(t("clsui.subject.empty_title"), t("clsui.subject.empty_hint"), t("clsui.subject.add_root")),
            empty_icon="sitemap",
        )
        self._collapsed: set[int] = set()
        self._busy = False  # True while the tree is rebuilt or the expansion is forced: not a user gesture
        self._total = 0
        self.tree.itemExpanded.connect(lambda item: self._remember_expansion(item, collapsed=False))
        self.tree.itemCollapsed.connect(lambda item: self._remember_expansion(item, collapsed=True))

        def has_item() -> bool:
            return self.selected_id() is not None

        self.add_root_button = self.add_action(
            t("clsui.subject.add_root"), self.add_root, icon="plus", primary=True,
            tooltip=t("clsui.subject.add_root_tip"),
        )
        self.add_child_button = self.add_action(
            t("clsui.subject.add_child"), self.add_child, icon="folder-plus",
            condition=lambda: has_item() and not self.selected_archived(),
        )
        self.edit_button = self.add_action(t("common.edit"), self.edit_selected, icon="pencil", condition=has_item)
        self.move_button = self.add_action(
            t("clsui.subject.move"), self.move_selected, icon="sitemap",
            condition=lambda: has_item() and not self.selected_archived(),
        )
        self.archive_button = self.add_action(t("common.archive"), self.toggle_archive, icon="archive", condition=has_item)
        self.actions.addStretch(1)
        self.add_move_strip(self.move, self.can_move)
        KeyActions(self.tree, on_delete=self.archive_selected, on_move=self.move)
        self.refresh()

    # ------------------------------------------------------------------ data
    def refresh(self) -> None:
        """Reload the tree; selection, search and the collapsed branches are kept (by subject id)."""
        conn = self.session.conn
        keep = self.selected_id()
        nodes = classification.subject_tree(conn, self.show_archived.isChecked())
        self._total = 0
        self._busy = True
        self.tree.blockSignals(True)
        self.tree.clear()
        for node in nodes:
            self._add_node(self.tree.invisibleRootItem(), node)
        self.tree.blockSignals(False)
        self._busy = False
        self.apply_filter()
        if keep is not None:
            self.select_id(keep)
        self.on_selection_changed()

    def _add_node(self, parent: QTreeWidgetItem, node: classification.SubjectNode) -> None:
        item = QTreeWidgetItem(
            parent, [node.name, usage_text(self.session.conn, "subject", node.id), archived_state_text(node.archived)]
        )
        item.setData(0, ID_ROLE, node.id)
        item.setData(0, ARCHIVED_ROLE, node.archived)
        item.setData(0, KEY_ROLE, classification.name_key(node.name))
        item.setToolTip(0, literal_html(node.name))  # a long name is cut off in the column: hovering shows it whole
        style_archived(item, node.archived, COLUMNS)
        self._total += 1
        for child in node.children:
            self._add_node(item, child)

    # ------------------------------------------------------------------ expansion and search
    def _remember_expansion(self, item: QTreeWidgetItem, *, collapsed: bool) -> None:
        if self._busy:
            return
        subject_id = item.data(0, ID_ROLE)
        (self._collapsed.add if collapsed else self._collapsed.discard)(subject_id)

    def apply_filter(self) -> None:
        """Show subjects matching every word of the search (plus the ancestors that lead to them)."""
        words = classification.name_key(self.search.text()).split()
        self._busy = True
        try:
            visible = sum(self._visit(self.tree.topLevelItem(i), words) for i in range(self.tree.topLevelItemCount()))
        finally:
            self._busy = False
        self.drop_hidden_selection()
        self.update_placeholder(self._total, visible)
        self.on_selection_changed()

    def _visit(self, item: QTreeWidgetItem, words: list[str]) -> int:
        """Set the visibility / expansion of *item*'s subtree; returns how many of its items are visible."""
        shown_below = sum(self._visit(child, words) for child in child_items(item))
        matches = all(word in item.data(0, KEY_ROLE) for word in words)
        visible = matches or shown_below > 0
        item.setHidden(not visible)
        keep_open = item.data(0, ID_ROLE) not in self._collapsed
        item.setExpanded(keep_open or (bool(words) and shown_below > 0))
        return shown_below + (1 if visible else 0)

    def _reveal(self, subject_id: int | None) -> None:
        """Make sure a subject and every ancestor above it will be shown expanded after the next refresh."""
        conn = self.session.conn
        while subject_id is not None:
            self._collapsed.discard(subject_id)
            row = classification.get_subject(conn, subject_id)
            subject_id = row["parent_id"] if row is not None else None

    # ------------------------------------------------------------------ selection
    def selected_archived(self) -> bool:
        item = self.current_item()
        return bool(item is not None and item.data(0, ARCHIVED_ROLE))

    def on_selection_changed(self) -> None:
        archived = self.selected_archived()
        self.archive_button.setText(t("common.restore") if archived else t("common.archive"))
        self.after_change()

    def on_item_activated(self, item: QTreeWidgetItem) -> None:
        """Enter / double click: edit (read-only: show) the subject."""
        subject_id = item.data(0, ID_ROLE)
        if subject_id is not None:
            self.edit(int(subject_id))

    # ------------------------------------------------------------------ actions
    def on_add_requested(self) -> None:
        self.add_root()

    def add_root(self) -> None:
        self._add(None)

    def add_child(self) -> None:
        parent_id = self.selected_id()
        if parent_id is not None and not self.selected_archived():
            self._add(parent_id)

    def _add(self, parent_id: int | None) -> None:
        dialog = self.run_dialog(lambda: SubjectDialog(self.session, parent_id=parent_id, parent=self))
        if dialog is not None:
            self._reveal(dialog.parent_id)
            self.refresh()
            self.select_id(dialog.saved_id)

    def edit(self, subject_id: int) -> None:
        dialog = self.run_dialog(
            lambda: SubjectDialog(self.session, subject_id=subject_id, read_only=self.read_only, parent=self)
        )
        if dialog is not None:
            self._reveal(dialog.parent_id)
            self.refresh()
            self.select_id(subject_id)

    def edit_selected(self) -> None:
        subject_id = self.selected_id()
        if subject_id is not None:
            self.edit(subject_id)

    def move_selected(self) -> None:
        """Move the selected subject (with its subtree) under another parent."""
        subject_id = self.selected_id()
        if subject_id is None or self.read_only:
            return
        row = classification.get_subject(self.session.conn, subject_id)
        if row is None:
            self.refresh()
            return
        dialog = self.run_dialog(
            lambda: ParentChooserDialog(
                self.session, subject_id=subject_id, current_parent_id=row["parent_id"], parent=self
            )
        )
        if dialog is not None:
            self._reveal(dialog.chosen_parent_id())
            self.refresh()
            self.select_id(subject_id)

    def toggle_archive(self) -> None:
        if self.selected_archived():
            self.restore_selected()
        else:
            self.archive_selected()

    def archive_selected(self) -> None:
        """Delete key / archive button: archive the subject and its active subtree after a confirmation."""
        item = self.current_item()
        subject_id = self.selected_id()
        if item is None or subject_id is None or self.selected_archived() or self.read_only:
            return
        text = t("clsui.subject.archive_confirm", name=item.text(0), usage=item.text(1))
        below = self._active_below(item)
        if below:
            text += "\n\n" + t("clsui.subject.archive_children", count=below)
        if self.confirm_archive(text):
            self.mutate(lambda: classification.archive_subject(self.session, subject_id))

    @staticmethod
    def _active_below(item: QTreeWidgetItem) -> int:
        """How many non-archived subjects sit below *item* (they are archived together with it)."""
        count = 0
        for child in child_items(item):
            if not child.data(0, ARCHIVED_ROLE):
                count += 1 + SubjectsTab._active_below(child)
        return count

    def restore_selected(self) -> None:
        subject_id = self.selected_id()
        if subject_id is not None and self.selected_archived() and not self.read_only:
            self.mutate(lambda: classification.restore_subject(self.session, subject_id))

    # ------------------------------------------------------------------ ordering
    def _active_siblings(self, item: QTreeWidgetItem) -> list[QTreeWidgetItem]:
        parent = item.parent() or self.tree.invisibleRootItem()
        return [child for child in child_items(parent) if not child.data(0, ARCHIVED_ROLE)]

    def can_move(self, direction: str) -> bool:
        """True when the selected active subject has an active sibling to swap with in that direction."""
        item = self.current_item()
        if item is None or self.selected_id() is None or self.selected_archived():
            return False
        siblings = self._active_siblings(item)
        index = siblings.index(item)
        return index > 0 if direction == classification.UP else index < len(siblings) - 1

    def move(self, direction: str) -> None:
        subject_id = self.selected_id()
        if subject_id is None or self.read_only or not self.can_move(direction):
            return
        self.mutate(lambda: classification.move_subject(self.session, subject_id, direction))

    # ------------------------------------------------------------------ context menu
    def menu_entries(self, item: QTreeWidgetItem | None) -> list:
        """Context-menu entries ``(label, callback, enabled)``; a blank area only offers a new top-level subject."""
        writable = not self.read_only
        if item is None:
            return [(t("clsui.subject.add_root"), self.add_root, writable)]
        subject_id = int(item.data(0, ID_ROLE))
        archived = bool(item.data(0, ARCHIVED_ROLE))
        entries: list = [(t("common.edit") if writable else t("clsui.view"), lambda: self.edit(subject_id), True)]
        entries.append((t("clsui.subject.add_child"), self.add_child, writable and not archived))
        entries.append((t("clsui.subject.move"), self.move_selected, writable and not archived))
        if not archived:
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
