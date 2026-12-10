"""The categories / tags / priorities tabs: one ``NamedItemsTab`` driven by a ``ListSpec``.

* Categories and priorities are *ordered*: the list shows the service order, and the up/down buttons (or Alt+Up /
  Alt+Down) call ``move_category`` / ``move_priority``. Priorities show their rank (1 = most urgent).
* Tags are alphabetical (the service orders them); their columns can be sorted by clicking a header.
* Archived rows are listed last (only with "show archived"), muted and in italics, with the state in words.
* The search looks at the names only and folds them like the service does (``classification.name_key``: niqqud,
  final letters, direction marks, typographic quotes and dashes); it never leaves a hidden row selected.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from PySide6.QtCore import QPoint, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QStackedLayout, QTableWidgetItem, QWidget

from researchmanager.core import classification
from researchmanager.i18n import t
from researchmanager.ui import theme
from researchmanager.ui.editors.classification_editors import NamedItemDialog
from researchmanager.ui.widgets.classification_common import (
    ClassificationTab,
    KeyActions,
    archived_state_text,
    chip_icon,
    color_name,
    lead_header,
    usage_text,
)
from researchmanager.ui.widgets.classification_style import literal_html
from researchmanager.ui.widgets.empty_state import EmptyState
from researchmanager.ui.widgets.entity_table import Column, EntityTable
from researchmanager.ui.widgets.page_scaffold import PageScaffold


@dataclass(frozen=True)
class ListSpec:
    """What differs between the three list tabs. ``kind`` also names the catalog texts (``clsui.<kind>.*``)."""

    kind: str
    table: str
    list_rows: Callable[[sqlite3.Connection, bool], list[sqlite3.Row]]
    archive: Callable[[Any, int], None]
    restore: Callable[[Any, int], None]
    move: Callable[[Any, int, str], bool] | None = None
    ranked: bool = False
    sortable: bool = False
    icon: str = "tag"


SPECS: dict[str, ListSpec] = {
    "category": ListSpec(
        "category", "category", classification.list_categories, classification.archive_category,
        classification.restore_category, classification.move_category, icon="folders",
    ),
    "tag": ListSpec(
        "tag", "tag", classification.list_tags, classification.archive_tag, classification.restore_tag,
        sortable=True, icon="tag",
    ),
    "priority": ListSpec(
        "priority", "priority_level", classification.list_priorities, classification.archive_priority,
        classification.restore_priority, classification.move_priority, ranked=True, icon="flag",
    ),
}


def _style(row: Mapping[str, Any], item: QTableWidgetItem) -> None:
    """Muted italic for archived rows (the state column says so in words as well)."""
    if row["archived"]:
        font = item.font()
        font.setItalic(True)
        item.setFont(font)
        item.setForeground(QColor(theme.current().muted))


def _style_name(row: Mapping[str, Any], item: QTableWidgetItem) -> None:
    """Name cell: the colour chip next to the name (the colour's own name has its column) and the whole name as a
    tooltip (the column cuts a long name off)."""
    item.setIcon(chip_icon(row["color"]))
    item.setToolTip(literal_html(row["name"]))
    _style(row, item)


class NameTable(EntityTable):
    """``EntityTable`` whose search looks at the *name* column only, folded like the service folds names
    (``classification.name_key``), and that never keeps a selection the search has hidden.

    The stock table matches every displayed cell, so searching "פעיל" listed every active row and "שימוש" every
    unused one, and it folded with ``store.norm`` only (a pasted direction mark found nothing).
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._name_keys: dict[int, str] = {}

    def set_rows(self, rows, *, id_key: str = "id") -> None:  # noqa: ANN001 - same signature as the base class
        data = list(rows)
        self._name_keys = {int(row[id_key]): classification.name_key(row["name"]) for row in data}
        super().set_rows(data, id_key=id_key)

    def apply_filter(self, text: str, *, raw: bool = False) -> int:
        """Hide the rows whose name lacks a word of *text*; returns how many rows stay visible."""
        needle = text if raw else classification.name_key(text)
        self._filter_needle = needle
        words = needle.split()
        shown = 0
        for r in range(self.rowCount()):
            haystack = self._name_keys.get(self.row_id_at(r), "")
            visible = all(word in haystack for word in words)
            self.setRowHidden(r, not visible)
            shown += visible
        if any(self.isRowHidden(index.row()) for index in self.selectionModel().selectedRows()):
            self.selectionModel().clear()
        return shown


class NamedItemsView(QWidget):
    """A ``NameTable`` plus the right placeholder: "nothing yet" (with the add action) or "no matches".

    The same surface as ``entity_table.EntityView`` (which always builds the stock, all-columns table).
    """

    row_activated = Signal(int)
    current_id_changed = Signal(object)
    context_requested = Signal(object, QPoint)
    empty_action_clicked = Signal()

    def __init__(
        self,
        columns: list[Column],
        *,
        empty_title: str,
        empty_hint: str,
        empty_action: str,
        accessible_name: str,
        empty_icon: str,
    ) -> None:
        super().__init__()
        self._empty_texts = (empty_title, empty_hint, empty_action)
        self._empty_icon = empty_icon
        self.table = NameTable(columns, accessible_name=accessible_name)
        self.empty = EmptyState(*self._empty_texts, icon_name=empty_icon)
        self._stack = QStackedLayout(self)
        self._stack.setContentsMargins(0, 0, 0, 0)
        self._stack.addWidget(self.table)
        self._stack.addWidget(self.empty)
        self.table.row_activated.connect(self.row_activated)
        self.table.current_id_changed.connect(self.current_id_changed)
        self.table.context_requested.connect(self.context_requested)
        self.empty.action_clicked.connect(self._on_empty_action)
        self._showing_no_results = False
        self._update_view()

    def set_rows(self, rows) -> None:  # noqa: ANN001 - any iterable of row mappings
        self.table.set_rows(rows)
        self._update_view()

    def apply_filter(self, text: str) -> int:
        shown = self.table.apply_filter(text)
        self._update_view()
        return shown

    def set_empty_action_enabled(self, enabled: bool) -> None:
        self.empty.set_action_enabled(enabled)

    def current_id(self) -> int | None:
        return self.table.current_id()

    def select_id(self, row_id: int) -> bool:
        return self.table.select_id(row_id)

    def showing_placeholder(self) -> bool:
        return self._stack.currentWidget() is self.empty

    def showing_no_results(self) -> bool:
        return self.showing_placeholder() and self._showing_no_results

    def _update_view(self) -> None:
        total = self.table.total_count()
        if total == 0:
            self._showing_no_results = False
            self.empty.set_texts(*self._empty_texts)
            self.empty.set_icon_name(self._empty_icon)
            self._stack.setCurrentWidget(self.empty)
        elif self.table.visible_count() == 0:
            self._showing_no_results = True
            self.empty.set_texts(t("widgets.no_results"), t("widgets.no_results_hint"), t("widgets.clear_search"))
            self.empty.set_icon_name("search")
            self._stack.setCurrentWidget(self.empty)
        else:
            self._showing_no_results = False
            self._stack.setCurrentWidget(self.table)

    def _on_empty_action(self) -> None:
        if self._showing_no_results:
            self.apply_filter("")
        self.empty_action_clicked.emit()  # the page also clears its search box when a search found nothing


class NamedItemsTab(ClassificationTab):
    """Table of categories, tags or priorities with add / edit / archive / restore / move."""

    def __init__(self, page: PageScaffold, spec: ListSpec) -> None:
        self.spec = spec
        kind = spec.kind
        super().__init__(page, intro=t(f"clsui.{kind}.intro"))
        columns = [Column("name", t("common.name"), stretch=True, decorate=_style_name)]
        if spec.ranked:
            columns.append(Column("rank", t("clsui.col.rank"), kind="number", decorate=_style))
        columns += [
            Column("color_name", t("clsui.col.color"), decorate=_style),
            Column("usage", t("clsui.col.usage"), decorate=_style),
            Column("state", t("common.status"), decorate=_style),
        ]
        self.view = NamedItemsView(
            columns,
            empty_title=t(f"clsui.{kind}.empty_title"),
            empty_hint=t(f"clsui.{kind}.empty_hint"),
            empty_action=t(f"clsui.{kind}.add"),
            accessible_name=t(f"clsui.{kind}.table"),
            empty_icon=spec.icon,
        )
        self._order: list[int] = []
        # The theme's cell padding is applied twice to a selected cell (its text jumps sideways): reset it there.
        self.view.table.setStyleSheet("QTableView::item:selected { padding: 0px; }")
        header = self.view.table.horizontalHeader()
        lead_header(header)
        header.setSectionsClickable(spec.sortable)
        self.content.addWidget(self.view, 1)

        self.add_button = self.add_action(
            t(f"clsui.{kind}.add"), self.add, icon="plus", primary=True, tooltip=t(f"clsui.{kind}.add_tip")
        )
        self.edit_button = self.add_action(
            t("common.edit"), self.edit_selected, icon="pencil", condition=lambda: self.selected_id() is not None
        )
        self.archive_button = self.add_action(
            t("common.archive"), self.toggle_archive, icon="archive", condition=lambda: self.selected_id() is not None
        )
        self.actions.addStretch(1)
        if spec.move is not None:
            self.add_move_strip(self.move, self.can_move)
        KeyActions(self.view.table, on_delete=self.archive_selected, on_move=self.move if spec.move else None)

        self.view.row_activated.connect(self.open_row)
        self.view.current_id_changed.connect(lambda _id: self._sync())
        self.view.context_requested.connect(self._on_context)
        self.view.empty_action_clicked.connect(self._on_empty_action)
        self.search.query_changed.connect(self._on_query)
        self.refresh()

    # ------------------------------------------------------------------ data
    def _row(self, conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
        archived = row["archived_at"] is not None
        return {
            "id": row["id"],
            "name": row["name"],
            "color": row["color"],
            "color_name": color_name(row["color"]),
            "usage": usage_text(conn, self.spec.table, row["id"]),
            "archived": archived,
            "state": archived_state_text(archived),
            "rank": None if archived or not self.spec.ranked else row["rank"],
        }

    def refresh(self) -> None:
        """Reload from the database; the selection (by id), search and sort are kept."""
        conn = self.session.conn
        rows = [self._row(conn, r) for r in self.spec.list_rows(conn, self.show_archived.isChecked())]
        self._order = [r["id"] for r in rows if not r["archived"]]
        self.view.set_rows(rows)
        self._sync()

    def selected_id(self) -> int | None:
        return self.view.current_id()

    def empty_states(self) -> list[EmptyState]:
        return [self.view.empty]

    def focus_content(self) -> tuple[QWidget, ...]:
        return (self.view.table, self.view.empty.action_button)

    def select_id(self, row_id: int) -> bool:
        return self.view.select_id(row_id)

    def row(self, row_id: int | None) -> Mapping[str, Any] | None:
        return None if row_id is None else self.view.table.row_data(row_id)

    def _sync(self) -> None:
        """Selection-dependent chrome: the archive/restore button and every guard."""
        row = self.row(self.selected_id())
        restoring = row is not None and row["archived"]
        self.archive_button.setText(t("common.restore") if restoring else t("common.archive"))
        if self.move_strip is not None:
            self.move_strip.setVisible(not self.view.showing_placeholder())
        self.after_change()
        self.view.empty.action_button.setToolTip(t("widgets.read_only_tooltip") if self.read_only else "")
        self.view.set_empty_action_enabled(not self.read_only)

    # ------------------------------------------------------------------ search
    def _on_query(self, text: str) -> None:
        self.view.apply_filter(text)
        self._sync()

    def _on_empty_action(self) -> None:
        """The placeholder's button: "add" when nothing exists yet, "clear search" when a search found nothing."""
        if self.view.table.total_count() == 0:
            self.add()
        else:
            self.search.clear()  # the view has already cleared its own filter

    # ------------------------------------------------------------------ actions
    def add(self) -> None:
        dialog = self.run_dialog(lambda: NamedItemDialog(self.session, self.spec.kind, parent=self))
        if dialog is not None:
            self.refresh()
            self.select_id(dialog.saved_id)

    def edit(self, row_id: int) -> None:
        dialog = self.run_dialog(
            lambda: NamedItemDialog(
                self.session, self.spec.kind, item_id=row_id, read_only=self.read_only, parent=self
            )
        )
        if dialog is not None:
            self.refresh()
            self.select_id(row_id)

    def edit_selected(self) -> None:
        row_id = self.selected_id()
        if row_id is not None:
            self.edit(row_id)

    def open_row(self, row_id: int) -> None:
        """Enter / double click: edit, or just look at the item in a read-only session."""
        self.edit(row_id)

    def toggle_archive(self) -> None:
        row = self.row(self.selected_id())
        if row is None:
            return
        if row["archived"]:
            self.restore_selected()
        else:
            self.archive_selected()

    def archive_selected(self) -> None:
        """Delete key / archive button: archive the selected active item after explaining the consequences."""
        row = self.row(self.selected_id())
        if row is None or row["archived"] or self.read_only:
            return
        text = t(f"clsui.{self.spec.kind}.archive_confirm", name=row["name"], usage=row["usage"])
        if self.confirm_archive(text):
            self.mutate(lambda: self.spec.archive(self.session, row["id"]))

    def restore_selected(self) -> None:
        row = self.row(self.selected_id())
        if row is not None and row["archived"] and not self.read_only:
            self.mutate(lambda: self.spec.restore(self.session, row["id"]))

    # ------------------------------------------------------------------ ordering
    def can_move(self, direction: str) -> bool:
        """True when the selected active item has a neighbour to swap with in that direction."""
        row_id = self.selected_id()
        if row_id not in self._order:
            return False
        index = self._order.index(row_id)
        return index > 0 if direction == classification.UP else index < len(self._order) - 1

    def move(self, direction: str) -> None:
        row_id = self.selected_id()
        move = self.spec.move
        if move is None or row_id is None or self.read_only or not self.can_move(direction):
            return
        self.mutate(lambda: move(self.session, row_id, direction))

    # ------------------------------------------------------------------ context menu
    def menu_entries(self, row_id: int | None) -> list:
        """Context-menu entries ``(label, callback, enabled)``; a blank area only offers "add"."""
        writable = not self.read_only
        if row_id is None:
            return [(t(f"clsui.{self.spec.kind}.add"), self.add, writable)]
        row = self.row(row_id)
        archived = bool(row and row["archived"])
        edit_label = t("common.edit") if writable else t("clsui.view")
        entries: list = [(edit_label, lambda: self.edit(row_id), True)]
        if self.spec.move is not None and not archived:
            entries += [
                None,
                (t("clsui.move_up"), lambda: self.move(classification.UP), writable and self.can_move(classification.UP)),
                (
                    t("clsui.move_down"),
                    lambda: self.move(classification.DOWN),
                    writable and self.can_move(classification.DOWN),
                ),
            ]
        entries += [None]
        if archived:
            entries.append((t("common.restore"), self.restore_selected, writable))
        else:
            entries.append((t("common.archive"), self.archive_selected, writable))
        return entries

    def _on_context(self, row_id: object, pos: QPoint) -> None:
        self.show_menu(self.menu_entries(row_id if isinstance(row_id, int) else None), pos)
