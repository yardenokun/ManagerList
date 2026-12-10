"""Shared pieces of the classification page: colour chips, usage text, keyboard actions and the tab frame.

Every tab of the page (categories, subjects, tags, priorities, status labels) is a ``ClassificationTab``: an intro
line, an action row, a filter row (search + "show archived") and a content row, with the same rules everywhere:

* Mutating controls are registered with the page's guard (``PageScaffold.guard``), so a read-only session disables
  them with the standard tooltip. Viewing stays possible (Enter / double click opens the editor read-only).
* Every service call goes through ``mutate``: a refused operation (``RMError``) is shown with ``dialogs.show_error``
  and the tab reloads from the database; nothing is cached across mutations, so no tab ever holds a stale id.
* Colour is always paired with text: a chip next to the Hebrew name, and the colour's own Hebrew name in a column.
* ``usage_text`` is the single place that turns the service's usage counts into display text.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Sequence
from functools import lru_cache

from PySide6.QtCore import QEvent, QObject, QPoint, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QKeyEvent, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QStackedLayout,
    QToolButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from researchmanager.core import classification
from researchmanager.errors import RMError
from researchmanager.i18n import ltr, t
from researchmanager.ui import dialogs, icons, theme
from researchmanager.ui.widgets.empty_state import EmptyState
from researchmanager.ui.widgets.entity_table import popup_menu
from researchmanager.ui.widgets.page_scaffold import PageScaffold
from researchmanager.ui.widgets.search_box import SearchBox
from researchmanager.ui.widgets.swatches import PALETTE

CHIP_SIZE = 16
ID_ROLE = Qt.ItemDataRole.UserRole
ARCHIVED_ROLE = Qt.ItemDataRole.UserRole + 1
KIND_ROLE = Qt.ItemDataRole.UserRole + 2
KEY_ROLE = Qt.ItemDataRole.UserRole + 3

_COLOR_NAMES = {hex_color: key for hex_color, key in PALETTE}
_USAGE_KEYS = {
    "projects": "clsui.usage.projects",
    "tasks": "clsui.usage.tasks",
    "work_types": "clsui.usage.work_types",
}
USAGE_SEPARATOR = " · "
TREE_ROWS = "QTreeView::item { padding: 5px 8px; }"  # the theme pads table cells; trees need the same air


# ------------------------------------------------------------------------------------------------ colour and usage


@lru_cache(maxsize=128)
def _chip(color: str | None, theme_name: str) -> QIcon:  # noqa: ARG001 - theme_name only keys the cache
    """A rounded square in *color* (``None``: a dashed empty outline, so the names stay aligned)."""
    scale = 2  # crisp at 125-200 % scaling
    pixmap = QPixmap(CHIP_SIZE * scale, CHIP_SIZE * scale)
    pixmap.fill(Qt.GlobalColor.transparent)
    pixmap.setDevicePixelRatio(scale)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    th = theme.current()
    if color:
        painter.setBrush(QColor(color))
        painter.setPen(QPen(QColor(th.border), 1))
    else:
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor(th.muted), 1.2, Qt.PenStyle.DashLine))
    painter.drawRoundedRect(QRectF(1, 1, CHIP_SIZE - 2, CHIP_SIZE - 2), 4, 4)
    painter.end()
    icon = QIcon()
    for mode in (QIcon.Mode.Normal, QIcon.Mode.Selected, QIcon.Mode.Active):
        icon.addPixmap(pixmap, mode)  # one pixmap for all modes: a selected row must not tint the colour it shows
    return icon


def chip_icon(color: str | None) -> QIcon:
    """Chip icon for a stored ``#rrggbb`` colour (or none)."""
    return _chip(color.lower() if color else None, theme.current().name)


def color_name(color: str | None) -> str:
    """The Hebrew name of a colour: a palette name, "no colour", or "custom colour (#rrggbb)"."""
    if not color:
        return t("color.none")
    key = _COLOR_NAMES.get(color.lower())
    return t(key) if key else t("color.custom", value=ltr(color))


def usage_text(conn: sqlite3.Connection, table: str, row_id: int) -> str:
    """How many records use a classification row, e.g. "פרויקטים: 2 · משימות: 14" (or "not in use").

    THE usage hook of the page: every column and confirmation text comes from here, from the real
    ``classification.usage_counts`` (it counts actual references, nothing is estimated). Replace this one function
    if usage ever needs to include records that live outside those tables.
    """
    counts = classification.usage_counts(conn, table, row_id)
    parts = [t(_USAGE_KEYS[key], n=count) for key, count in counts.items() if key in _USAGE_KEYS and count]
    return USAGE_SEPARATOR.join(parts) if parts else t("clsui.usage.none")


def lead_header(header: QHeaderView) -> None:
    """Header titles start at the same edge as the cell text (right in this RTL app) instead of floating centred."""
    header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeading | Qt.AlignmentFlag.AlignVCenter)


def archived_state_text(archived: bool) -> str:
    return t("clsui.row.archived") if archived else t("clsui.row.active")


def style_archived(item: QTreeWidgetItem, archived: bool, column_count: int) -> None:
    """Muted italic text for an archived row (the state column also says so in words)."""
    if not archived:
        return
    muted = QColor(theme.current().muted)
    for column in range(column_count):
        font = item.font(column)
        font.setItalic(True)
        item.setFont(column, font)
        item.setForeground(column, muted)


# ------------------------------------------------------------------------------------------------ keyboard


class KeyActions(QObject):
    """Event filter giving a list or tree its Delete (archive) and Alt+Up / Alt+Down (move) shortcuts."""

    def __init__(
        self,
        target: QWidget,
        *,
        on_delete: Callable[[], None],
        on_move: Callable[[str], None] | None = None,
    ) -> None:
        super().__init__(target)
        self._on_delete = on_delete
        self._on_move = on_move
        target.installEventFilter(self)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802 - Qt override
        if event.type() != QEvent.Type.KeyPress or not isinstance(event, QKeyEvent):
            return False
        key, modifiers = event.key(), event.modifiers()
        other = Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier | Qt.KeyboardModifier.MetaModifier
        if key == Qt.Key.Key_Delete and not modifiers & (other | Qt.KeyboardModifier.AltModifier):
            self._on_delete()
            return True
        if self._on_move is not None and modifiers & Qt.KeyboardModifier.AltModifier and not modifiers & other:
            if key == Qt.Key.Key_Up:
                self._on_move(classification.UP)
                return True
            if key == Qt.Key.Key_Down:
                self._on_move(classification.DOWN)
                return True
        return False


# ------------------------------------------------------------------------------------------------ the tab frame


class ClassificationTab(QWidget):
    """Frame shared by the five tabs; subclasses fill ``actions`` / ``content`` and implement ``refresh``."""

    def __init__(self, page: PageScaffold, *, intro: str) -> None:
        super().__init__()
        self.page = page
        self.session = page.session
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 12, 0, 0)
        root.setSpacing(10)
        self.intro_label = QLabel(intro)
        self.intro_label.setObjectName("muted")
        self.intro_label.setWordWrap(True)
        root.addWidget(self.intro_label)
        self.actions = QHBoxLayout()
        self.actions.setSpacing(8)
        root.addLayout(self.actions)
        self.filters = QHBoxLayout()
        self.filters.setSpacing(12)
        root.addLayout(self.filters)
        self.content = QHBoxLayout()
        self.content.setSpacing(8)
        root.addLayout(self.content, 1)
        self.search = SearchBox()
        self.search.setMaximumWidth(340)
        self.show_archived = QCheckBox(t("clsui.show_archived"))
        self.filters.addWidget(self.search, 1)
        self.filters.addStretch(1)
        self.filters.addWidget(self.show_archived)
        self.show_archived.toggled.connect(lambda _checked: self.refresh())
        self.move_strip: QWidget | None = None
        self.move_up_button: QToolButton | None = None
        self.move_down_button: QToolButton | None = None

    # ------------------------------------------------------------------ to implement
    def refresh(self) -> None:
        raise NotImplementedError

    def selected_id(self) -> int | None:
        raise NotImplementedError

    # ------------------------------------------------------------------ building
    @property
    def read_only(self) -> bool:
        return self.page.read_only

    def add_action(
        self,
        text: str,
        callback: Callable[[], None],
        *,
        icon: str,
        primary: bool = False,
        tooltip: str = "",
        condition: Callable[[], bool] | None = None,
    ) -> QPushButton:
        """A guarded toolbar button (disabled in a read-only session, with the standard tooltip)."""
        button = QPushButton(text)
        button.setIcon(icons.icon(icon, size=18, color=theme.current().accent_text if primary else None))
        if primary:
            button.setObjectName("primary")
        if tooltip:
            button.setToolTip(tooltip)
        button.clicked.connect(lambda _checked=False: callback())
        self.actions.addWidget(button)
        self.page.guard(button, condition)
        return button

    def add_move_strip(self, on_move: Callable[[str], None], can_move: Callable[[str], bool]) -> None:
        """Up/down buttons beside the list (they call the service reorder functions through *on_move*)."""
        self.move_strip = QWidget()
        strip = QVBoxLayout(self.move_strip)
        strip.setContentsMargins(0, 0, 0, 0)
        strip.setSpacing(6)
        for name, direction, tip, attr in (
            ("arrow-up", classification.UP, t("clsui.move_up"), "move_up_button"),
            ("arrow-down", classification.DOWN, t("clsui.move_down"), "move_down_button"),
        ):
            button = QToolButton()
            button.setIcon(icons.icon(name, size=18, color=None))
            button.setFixedSize(34, 34)
            button.setToolTip(tip)
            button.setAccessibleName(tip)
            button.clicked.connect(lambda _checked=False, d=direction: on_move(d))
            strip.addWidget(button)
            self.page.guard(button, lambda d=direction: can_move(d))
            setattr(self, attr, button)
        strip.addStretch(1)
        self.content.addWidget(self.move_strip)

    # ------------------------------------------------------------------ running things
    def mutate(self, action: Callable[[], object]) -> bool:
        """Run a service call; a refused one is shown to the user. Always reloads afterwards."""
        try:
            action()
        except RMError as error:
            dialogs.show_error(self, error)
            self.refresh()
            return False
        self.refresh()
        return True

    def run_dialog(self, factory: Callable[[], object]):
        """Build and run an editor; returns it when it was saved, else ``None`` (a vanished row is reported)."""
        try:
            dialog = factory()
        except RMError as error:
            dialogs.show_error(self, error)
            self.refresh()
            return None
        return dialog if dialog.exec() else None

    def confirm_archive(self, text: str) -> bool:
        return dialogs.confirm(self, text, title=t("clsui.archive_title"), yes=t("common.archive"))

    def show_menu(self, entries: Sequence, pos: QPoint) -> None:
        popup_menu(self, pos, entries)

    def after_change(self) -> None:
        """Re-evaluate every guard (selection or data changed)."""
        self.page.refresh_guards()


# ------------------------------------------------------------------------------------------------ tree tabs


class TreeTab(ClassificationTab):
    """A tab whose content is a ``QTreeWidget`` with an empty / no-results placeholder (subjects, status labels)."""

    def __init__(
        self,
        page: PageScaffold,
        *,
        intro: str,
        headers: Sequence[str],
        accessible_name: str,
        empty: tuple[str, str, str],
        empty_icon: str,
    ) -> None:
        super().__init__(page, intro=intro)
        self._empty_texts = empty
        self._empty_icon = empty_icon
        self.tree = QTreeWidget()
        self.tree.setColumnCount(len(headers))
        self.tree.setHeaderLabels(list(headers))
        self.tree.setAccessibleName(accessible_name)
        self.tree.setEditTriggers(QTreeWidget.EditTrigger.NoEditTriggers)
        self.tree.setSelectionMode(QTreeWidget.SelectionMode.SingleSelection)
        self.tree.setAlternatingRowColors(True)
        self.tree.setExpandsOnDoubleClick(False)
        self.tree.setUniformRowHeights(True)
        self.tree.setIndentation(22)
        self.tree.setStyleSheet(TREE_ROWS)
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        header = self.tree.header()
        lead_header(header)
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for column in range(1, len(headers)):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        self.empty = EmptyState(*empty, icon_name=empty_icon)
        holder = QWidget()
        self._stack = QStackedLayout(holder)
        self._stack.setContentsMargins(0, 0, 0, 0)
        self._stack.addWidget(self.tree)
        self._stack.addWidget(self.empty)
        self.content.addWidget(holder, 1)
        self._no_results = False
        self.search.query_changed.connect(lambda _text: self.apply_filter())
        self.tree.currentItemChanged.connect(lambda *_args: self.on_selection_changed())
        self.tree.itemActivated.connect(lambda item, _column: self.on_item_activated(item))
        self.tree.customContextMenuRequested.connect(self._on_context)
        self.empty.action_clicked.connect(self._on_empty_action)

    # ------------------------------------------------------------------ hooks
    def apply_filter(self) -> None:
        raise NotImplementedError

    def on_selection_changed(self) -> None:
        self.after_change()

    def on_item_activated(self, item: QTreeWidgetItem) -> None:
        raise NotImplementedError

    def menu_entries(self, item: QTreeWidgetItem | None) -> list:
        raise NotImplementedError

    def on_add_requested(self) -> None:
        raise NotImplementedError

    # ------------------------------------------------------------------ selection
    def current_item(self) -> QTreeWidgetItem | None:
        return self.tree.currentItem()

    def selected_id(self) -> int | None:
        item = self.tree.currentItem()
        value = item.data(0, ID_ROLE) if item is not None else None
        if item is None or item.data(0, KIND_ROLE) == "group" or value is None:
            return None
        return int(value)

    def find_item(self, row_id: int) -> QTreeWidgetItem | None:
        stack = [self.tree.topLevelItem(i) for i in range(self.tree.topLevelItemCount())]
        while stack:
            item = stack.pop()
            if item.data(0, KIND_ROLE) != "group" and item.data(0, ID_ROLE) == row_id:
                return item
            stack.extend(item.child(i) for i in range(item.childCount()))
        return None

    def select_id(self, row_id: int) -> bool:
        item = self.find_item(row_id)
        if item is None or item.isHidden():
            return False
        self.tree.setCurrentItem(item)
        return True

    # ------------------------------------------------------------------ placeholder
    def update_placeholder(self, total: int, visible: int) -> None:
        """Show the tree, "nothing yet" (with the add action) or "no matches" (with clear search)."""
        self._no_results = total > 0 and visible == 0
        if total == 0:
            self.empty.set_texts(*self._empty_texts)
            self.empty.set_icon_name(self._empty_icon)
            self.empty.action_button.setToolTip(t("widgets.read_only_tooltip") if self.read_only else "")
            self.empty.set_action_enabled(not self.read_only)
            self._stack.setCurrentWidget(self.empty)
        elif self._no_results:
            self.empty.set_texts(t("widgets.no_results"), t("widgets.no_results_hint"), t("widgets.clear_search"))
            self.empty.set_icon_name("search")
            self.empty.action_button.setToolTip("")
            self.empty.set_action_enabled(True)
            self._stack.setCurrentWidget(self.empty)
        else:
            self._stack.setCurrentWidget(self.tree)
        if self.move_strip is not None:
            self.move_strip.setVisible(not self.showing_placeholder())

    def showing_placeholder(self) -> bool:
        return self._stack.currentWidget() is self.empty

    def showing_no_results(self) -> bool:
        return self.showing_placeholder() and self._no_results

    def _on_empty_action(self) -> None:
        if self._no_results:
            self.search.clear()
            self.apply_filter()
        else:
            self.on_add_requested()

    def _on_context(self, pos: QPoint) -> None:
        item = self.tree.itemAt(pos)
        if item is not None:
            self.tree.setCurrentItem(item)
        self.show_menu(self.menu_entries(item), self.tree.viewport().mapToGlobal(pos))
