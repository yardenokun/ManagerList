"""Helper widgets of the workflow designer: ordered item panel, stage summary, validation panel, version history.

* ``ItemPanel``       toolbar (add / edit / remove / move) above an ``EntityView``; every list of the designer (stages,
                      steps, deliverables, gates, required fields, transitions) is one. It only emits requests; the
                      designer calls the services. Keyboard: Enter / double click edit, Delete removes, Insert adds,
                      Alt+Up / Alt+Down move.
* ``StageSummary``    the read view of one stage (details tab) with the stable key shown LTR and explained.
* ``ValidationPanel`` the live list of blocking problems and advisories; activating one emits ``finding_activated``.
* ``VersionHistoryDialog`` every version of a definition (read-only) with a "view" action.
* ``PlaceholderStack`` content that shows an empty-state page until there is something to show.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from PySide6.QtCore import QPoint, Qt, Signal
from PySide6.QtGui import QIcon, QKeySequence, QShortcut, QTransform
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from researchmanager.core.workflow_defs_model import StageInfo, VersionInfo, list_versions
from researchmanager.i18n import fmt_iso_datetime, t
from researchmanager.ui import icons, theme
from researchmanager.ui.dialogs import LtrLabel, StartLabel
from researchmanager.ui.editors import workflow_designer_text as txt
from researchmanager.ui.editors.workflow_designer_flow import FlowLayout
from researchmanager.ui.widgets.empty_state import EmptyState
from researchmanager.ui.widgets.entity_table import Column, EntityView

BUTTON_ICON = 18
LIST_ROWS_SHOWN = 4  # findings shown at once in the validation panel (the list scrolls beyond that)
LIST_ROW_HEIGHT = 26
TOOL_SIZE = 32  # minimum hit target of icon-only buttons

# -------------------------------------------------------------------------------------------------- icons


def flipped_icon(name: str, size: int = BUTTON_ICON) -> QIcon:
    """An icon mirrored left-right: a "forward" arrow of the bundled set points right, the flow of this
    right-to-left application runs to the left."""
    pixmap = icons.icon(name, size=size, rtl=False).pixmap(size, size)
    return QIcon(pixmap.transformed(QTransform().scale(-1, 1)))


def kind_icon(kind: str) -> QIcon:
    """Icon of a transition kind (always shown next to its Hebrew name, never alone)."""
    if kind == "advance":
        return icons.icon("arrow-left", size=16, rtl=False)  # left = forward when reading right to left
    if kind == "skip":
        return flipped_icon("player-skip-forward", 16)
    if kind == "branch":
        return icons.icon("git-branch", size=16)
    if kind == "rework":
        return icons.icon("arrow-back-up", size=16)
    return icons.icon("lock-open", size=16)


def mark_icon(stage: StageInfo) -> QIcon | None:
    """Icon of the most telling mark of a stage (the words are in the cell next to it)."""
    if stage.is_initial:
        return flipped_icon("player-play", 16)
    if stage.is_terminal:
        return icons.icon("flag", size=16)
    if stage.is_optional:
        return icons.icon("circle-dashed", size=16)
    return None


def gate_kind_icon(kind: str) -> QIcon:
    names = {"approval": "circle-check", "checklist": "checklist", "deliverable": "file"}
    return icons.icon(names.get(kind, "circle-check"), size=16)


# -------------------------------------------------------------------------------------------------- placeholder


class PlaceholderStack(QStackedWidget):
    """Shows ``placeholder`` (an empty state) until ``show_content(True)``, then ``content``."""

    def __init__(self, content: QWidget, placeholder_text: str, hint: str = "", *, icon_name: str = "list-details",
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.content = content
        self.placeholder = EmptyState(placeholder_text, hint, icon_name=icon_name)
        self.addWidget(self.placeholder)
        self.addWidget(content)
        self.setCurrentWidget(self.placeholder)

    def show_content(self, visible: bool) -> None:
        self.setCurrentWidget(self.content if visible else self.placeholder)

    def set_placeholder(self, text: str, hint: str = "") -> None:
        self.placeholder.set_texts(text, hint)


# -------------------------------------------------------------------------------------------------- item panel


@dataclass
class _Extra:
    widget: QWidget
    needs_selection: bool
    tooltip: str
    available: bool = True  # the owner's own condition (for example "there is something to restore")
    unavailable_tip: str = ""


class ItemPanel(QWidget):
    """A list with a toolbar. Requests are signals carrying the row id; the owner performs them."""

    add_requested = Signal()
    edit_requested = Signal(int)
    remove_requested = Signal(int)
    move_requested = Signal(int, int)  # row id, -1 (up) / +1 (down)
    current_id_changed = Signal(object)
    context_requested = Signal(object, QPoint)

    def __init__(
        self,
        columns: Sequence[Column],
        *,
        add_text: str,
        empty_title: str,
        empty_hint: str = "",
        edit_text: str | None = None,
        remove_text: str | None = None,
        accessible_name: str = "",
        movable: bool = False,
        compact: bool = False,
        note: str = "",
        empty_icon: str = "circle-dashed",
        min_section: int | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._editable = True
        self._reason = ""
        self._add_allowed = True
        self._add_reason = ""
        self._move_blocked = ""
        self._compact = compact
        self._movable = movable
        self._extras: list[_Extra] = []
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(8)
        self.note_label = QLabel(note)
        self.note_label.setObjectName("muted")
        self.note_label.setWordWrap(True)
        self.note_label.setVisible(bool(note))
        root.addWidget(self.note_label)
        toolbar_host = QWidget()
        self.toolbar = FlowLayout(toolbar_host, spacing=6)  # wraps instead of widening the panel (see FlowLayout)
        root.addWidget(toolbar_host)
        self.view = EntityView(
            columns, empty_title=empty_title, empty_hint=empty_hint, empty_action=add_text,
            accessible_name=accessible_name, empty_icon=empty_icon,
        )
        root.addWidget(self.view, 1)
        header = self.view.table.horizontalHeader()
        if min_section is not None:
            header.setMinimumSectionSize(min_section)  # stretch columns keep a readable width, the table scrolls
        if movable:  # the order IS the content: a header click must not show a different order than the moves act on
            header.setSectionsClickable(False)
            header.setSortIndicatorShown(False)
        self._lead = 0
        self.add_button = self._push(add_text, "plus", primary=True)
        self.add_button.clicked.connect(lambda: self.add_requested.emit())
        self.edit_button = self._secondary(edit_text or t("wfd.panel.edit"), "pencil")
        self.edit_button.clicked.connect(lambda: self._emit_for_current(self.edit_requested))
        self.remove_button = self._secondary(remove_text or t("wfd.panel.remove"), "trash")
        self.remove_button.clicked.connect(lambda: self._emit_for_current(self.remove_requested))
        self.toolbar.add_stretch()
        self.up_button = self.down_button = None
        if movable:
            group = QWidget()  # one unit for the flow layout: the two arrows never part on a wrapped row
            group_row = QHBoxLayout(group)
            group_row.setContentsMargins(0, 0, 0, 0)
            group_row.setSpacing(6)
            self.up_button = self._tool(t("wfd.panel.move_up"), "arrow-up", into=group_row)
            self.down_button = self._tool(t("wfd.panel.move_down"), "arrow-down", into=group_row)
            self.up_button.clicked.connect(lambda: self._move(-1))
            self.down_button.clicked.connect(lambda: self._move(+1))
            self.toolbar.addWidget(group)
        self.view.current_id_changed.connect(self._on_current)
        self.view.row_activated.connect(self._on_activated)
        self.view.empty_action_clicked.connect(self._on_empty_action)
        self.view.context_requested.connect(self.context_requested)
        self._install_shortcuts()
        self._refresh_buttons()

    # ------------------------------------------------------------------ construction helpers
    def _add_lead(self, widget: QWidget) -> None:
        """Place ``widget`` among the leading buttons (before the stretch that separates the move buttons)."""
        self.toolbar.insert_widget(self._lead, widget)
        self._lead += 1

    def _push(self, text: str, icon_name: str, *, primary: bool = False) -> QPushButton:
        button = QPushButton(text)
        button.setIcon(icons.icon(icon_name, size=BUTTON_ICON, color=None))
        if primary:
            button.setObjectName("primary")
        self._add_lead(button)
        return button

    def _secondary(self, text: str, icon_name: str) -> QPushButton | QToolButton:
        return self._tool(text, icon_name) if self._compact else self._push(text, icon_name)

    def _tool(self, tooltip: str, icon_name: str, *, into: QHBoxLayout | None = None) -> QToolButton:
        """An icon-only button (tooltip and accessible name are its text); ``into`` puts it in a group instead of
        among the leading buttons."""
        button = QToolButton()
        button.setIcon(icons.icon(icon_name, size=BUTTON_ICON))
        button.setToolTip(tooltip)
        button.setAccessibleName(tooltip)
        button.setMinimumSize(TOOL_SIZE, TOOL_SIZE)
        if into is None:
            self._add_lead(button)
        else:
            into.addWidget(button)
        return button

    def _install_shortcuts(self) -> None:
        def bind(sequence: str, action: Callable[[], None]) -> None:
            shortcut = QShortcut(QKeySequence(sequence), self)
            shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            shortcut.activated.connect(action)

        bind("Delete", self._shortcut_remove)
        bind("Insert", self._shortcut_add)
        if self._movable:
            bind("Alt+Up", lambda: self._move(-1))
            bind("Alt+Down", lambda: self._move(+1))

    def add_extra_button(self, tooltip: str, icon_name: str, callback: Callable[[], None] | None = None, *,
                         needs_selection: bool = True) -> QToolButton:
        """An icon-only button after the standard ones (duplicate, rename ...): disabled like them when read-only."""
        button = self._tool(tooltip, icon_name)
        if callback is not None:
            button.clicked.connect(lambda _checked=False: callback())
        self._extras.append(_Extra(button, needs_selection, tooltip))
        self._refresh_buttons()
        return button

    def set_extra_available(self, button: QWidget, available: bool, reason: str = "") -> None:
        """Extra condition of an extra button (kept across selection changes); ``reason`` is its tooltip while off."""
        for extra in self._extras:
            if extra.widget is button:
                extra.available, extra.unavailable_tip = available, reason
        self._refresh_buttons()

    def add_toolbar_widget(self, widget: QWidget) -> None:
        """A custom control among the leading toolbar items (for example a filter check box)."""
        self._add_lead(widget)

    # ------------------------------------------------------------------ data
    def set_rows(self, rows: Sequence[Mapping[str, Any]]) -> None:
        self.view.set_rows(rows)
        self._add_cell_tooltips()
        self._refresh_buttons()

    def _add_cell_tooltips(self) -> None:
        """A cell that is cut short shows its whole text as a tooltip (cells that set their own tip keep it)."""
        table = self.view.table
        for row in range(table.rowCount()):
            for column in range(table.columnCount()):
                item = table.item(row, column)
                if item is not None and not item.toolTip() and item.text():
                    item.setToolTip(item.text())

    def current_id(self) -> int | None:
        return self.view.current_id()

    def select_id(self, row_id: int) -> bool:
        return self.view.select_id(row_id)

    def ids(self) -> list[int]:
        return self.view.table.ids()

    @property
    def table(self):
        return self.view.table

    # ------------------------------------------------------------------ state
    def set_editable(self, editable: bool, reason: str = "") -> None:
        """Enable the mutating controls (``reason`` is their tooltip while disabled)."""
        self._editable = editable
        self._reason = reason
        self._refresh_buttons()

    def set_add_allowed(self, allowed: bool, reason: str = "") -> None:
        """Extra condition of the add button (for example "there are no stages yet")."""
        self._add_allowed = allowed
        self._add_reason = reason
        self._refresh_buttons()

    def set_move_blocked(self, reason: str) -> None:
        """Block moving (for example while a search hides rows); ``""`` allows it again."""
        self._move_blocked = reason
        self._refresh_buttons()

    def _position_flags(self) -> tuple[bool, bool]:
        ids = self.ids()
        current = self.current_id()
        if current is None or current not in ids:
            return False, False
        index = ids.index(current)
        return index > 0, index < len(ids) - 1

    def _set(self, widget: QWidget, enabled: bool, tooltip: str, base: str = "") -> None:
        widget.setEnabled(enabled)
        widget.setToolTip(tooltip or base)

    def _refresh_buttons(self) -> None:
        has_row = self.current_id() is not None
        editable = self._editable
        blocked = self._reason
        add_ok = editable and self._add_allowed
        add_tip = blocked if not editable else (self._add_reason if not self._add_allowed else "")
        self._set(self.add_button, add_ok, add_tip)
        self.view.set_empty_action_enabled(add_ok)
        for button in (self.edit_button, self.remove_button):
            base = button.accessibleName() if self._compact else ""  # an icon-only button keeps its name as tooltip
            self._set(button, editable and has_row, blocked if not editable else "", base)
        for extra in self._extras:
            ok = editable and (has_row or not extra.needs_selection) and extra.available
            tip = blocked if not editable else (extra.unavailable_tip if not extra.available else "")
            self._set(extra.widget, ok, tip, extra.tooltip)
        if self.up_button is not None and self.down_button is not None:
            can_up, can_down = self._position_flags()
            movable = editable and not self._move_blocked
            tip = blocked if not editable else self._move_blocked
            self._set(self.up_button, movable and can_up, tip, self.up_button.accessibleName())
            self._set(self.down_button, movable and can_down, tip, self.down_button.accessibleName())

    # ------------------------------------------------------------------ events
    def _on_current(self, row_id: object) -> None:
        self._refresh_buttons()
        self.current_id_changed.emit(row_id)

    def _on_activated(self, row_id: int) -> None:
        if self._editable:
            self.edit_requested.emit(row_id)

    def _on_empty_action(self) -> None:
        if self._editable and self._add_allowed:
            self.add_requested.emit()

    def _emit_for_current(self, signal) -> None:
        row_id = self.current_id()
        if row_id is not None and self._editable:
            signal.emit(row_id)

    def _move(self, delta: int) -> None:
        row_id = self.current_id()
        if row_id is None or not self._editable or self._move_blocked:
            return
        can_up, can_down = self._position_flags()
        if (delta < 0 and can_up) or (delta > 0 and can_down):
            self.move_requested.emit(row_id, delta)

    def _shortcut_remove(self) -> None:
        self._emit_for_current(self.remove_requested)

    def _shortcut_add(self) -> None:
        if self._editable and self._add_allowed:
            self.add_requested.emit()


# -------------------------------------------------------------------------------------------------- summary


class StageSummary(QWidget):
    """Read view of one stage: every attribute, the stable key (LTR, explained) and what it contains."""

    edit_requested = Signal()
    rename_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(8)
        bar = QHBoxLayout()
        bar.setSpacing(6)
        self.edit_button = QPushButton(t("wfd.summary.edit"))
        self.edit_button.setObjectName("primary")
        self.edit_button.setIcon(icons.icon("pencil", size=BUTTON_ICON, color=None))
        self.edit_button.clicked.connect(lambda: self.edit_requested.emit())
        self.rename_button = QPushButton(t("wfd.summary.rename"))
        self.rename_button.setIcon(icons.icon("tag", size=BUTTON_ICON))
        self.rename_button.clicked.connect(lambda: self.rename_requested.emit())
        bar.addWidget(self.edit_button)
        bar.addWidget(self.rename_button)
        bar.addStretch(1)
        outer.addLayout(bar)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        outer.addWidget(scroll, 1)
        card = QFrame()
        card.setObjectName("card")
        form = QFormLayout(card)
        form.setContentsMargins(16, 12, 16, 12)
        form.setHorizontalSpacing(16)
        form.setVerticalSpacing(8)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self.values: dict[str, StartLabel] = {}
        for key in ("name", "marks", "description", "duration", "owner", "reviewer", "entry", "exit", "steps_done",
                    "content"):
            label = StartLabel()
            label.setWordWrap(True)
            label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
            self.values[key] = label
            if key == "name":
                label.setObjectName("subheading")
            form.addRow(t(f"wfd.summary.{key}"), label)
        self.key_label = LtrLabel()
        # LTR text, but at the start edge of its cell like the Hebrew values around it (an LTR label would sit at the
        # far left, away from its caption)
        self.key_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        key_box = QWidget()
        key_col = QVBoxLayout(key_box)
        key_col.setContentsMargins(0, 0, 0, 0)
        key_col.setSpacing(2)
        key_col.addWidget(self.key_label)
        self.key_note = QLabel(t("wfd.summary.key_note"))
        self.key_note.setObjectName("muted")
        self.key_note.setWordWrap(True)
        key_col.addWidget(self.key_note)
        form.insertRow(1, t("wfd.summary.key"), key_box)
        scroll.setWidget(card)

    def set_stage(self, stage: StageInfo | None, *, editable: bool = True, reason: str = "") -> None:
        for button in (self.edit_button, self.rename_button):
            button.setEnabled(editable and stage is not None)
            button.setToolTip("" if editable else reason)
        if stage is None:
            return
        v = self.values
        v["name"].setText(stage.name)
        self.key_label.setText(stage.stage_key)
        v["marks"].setText(txt.marks_text(stage) or t("wfd.summary.ordinary"))
        v["description"].setText(stage.description or t("wfd.summary.none"))
        v["duration"].setText(txt.duration_text(stage))
        v["owner"].setText(stage.owner_label or t("wfd.summary.none"))
        v["reviewer"].setText(stage.reviewer_label or t("wfd.summary.none"))
        v["entry"].setText(stage.entry_criteria or t("wfd.summary.none"))
        v["exit"].setText(stage.exit_criteria or t("wfd.summary.none"))
        v["steps_done"].setText(txt.yes_no(stage.require_steps_done))
        v["content"].setText(
            t("wfd.summary.content_value", steps=len(stage.step_templates), deliverables=len(stage.deliverables),
              gates=len(stage.gates), fields=len(stage.required_fields))
        )


# -------------------------------------------------------------------------------------------------- validation


class ValidationPanel(QFrame):
    """Summary line plus the list of findings; ``finding_activated(Finding)`` on click / Enter / double click."""

    finding_activated = Signal(object)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("card")
        self._findings: list[txt.Finding] = []
        self._expanded = True
        self._active = True
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 8, 12, 8)
        root.setSpacing(6)
        head = QHBoxLayout()
        head.setSpacing(8)
        self.icon_label = QLabel()
        self.icon_label.setFixedSize(20, 20)
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        self.summary.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.toggle = QToolButton()
        self.toggle.setMinimumSize(TOOL_SIZE, TOOL_SIZE)
        self.toggle.clicked.connect(self._toggle)
        head.addWidget(self.icon_label)
        head.addWidget(self.summary, 1)
        head.addWidget(self.toggle)
        root.addLayout(head)
        self.list = QListWidget()
        self.list.setAccessibleName(t("wfd.validation.list_name"))
        self.list.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.list.setUniformItemSizes(True)
        self.list.itemActivated.connect(self._activated)
        self.list.itemClicked.connect(self._activated)
        root.addWidget(self.list)
        self.set_findings([], checked=True)

    # ------------------------------------------------------------------ API
    def findings(self) -> list[txt.Finding]:
        return list(self._findings)

    def set_findings(self, findings: Sequence[txt.Finding], *, checked: bool = True) -> None:
        """Show ``findings``. ``checked=False`` (a published version) shows a neutral line instead of a verdict."""
        self._findings = list(findings)
        self._active = checked
        errors = [f for f in findings if f.severity == txt.SEVERITY_ERROR]
        warnings = [f for f in findings if f.severity == txt.SEVERITY_WARNING]
        th = theme.current()
        if not checked:
            icon_name, color, text = "info-circle", th.muted, t("wfd.validation.published")
        elif errors:
            icon_name, color = "alert-circle", th.danger
            text = t("wfd.validation.errors", count=len(errors))
            if warnings:
                text = t("wfd.validation.errors_warnings", count=len(errors), warnings=len(warnings))
        elif warnings:
            icon_name, color = "alert-triangle", th.warning
            text = t("wfd.validation.warnings", count=len(warnings))
        else:
            icon_name, color, text = "circle-check", th.success, t("wfd.validation.ok")
        self.icon_label.setPixmap(icons.icon(icon_name, size=20, color=color).pixmap(20, 20))
        self.summary.setText(text)
        self.summary.setStyleSheet(f"color: {color}; font-weight: 600;")
        self.list.clear()
        for finding in findings:
            error = finding.severity == txt.SEVERITY_ERROR
            item = QListWidgetItem(
                icons.icon("alert-circle" if error else "alert-triangle", size=16,
                           color=th.danger if error else th.warning),
                finding.message,
            )
            item.setToolTip(finding.message)
            self.list.addItem(item)
        rows = min(len(findings), LIST_ROWS_SHOWN)
        self.list.setFixedHeight(rows * LIST_ROW_HEIGHT + 2 * self.list.frameWidth() + 6)  # fits its rows, no empty space
        self._sync_visibility()

    def activate(self, index: int) -> None:
        """Open the finding at ``index`` (what a click on it does)."""
        if 0 <= index < len(self._findings):
            self.finding_activated.emit(self._findings[index])

    # ------------------------------------------------------------------ internals
    def _sync_visibility(self) -> None:
        has_rows = bool(self._findings)
        self.list.setVisible(has_rows and self._expanded)
        self.toggle.setVisible(has_rows)
        label = t("wfd.validation.hide") if self._expanded else t("wfd.validation.show")
        self.toggle.setToolTip(label)
        self.toggle.setAccessibleName(label)
        self.toggle.setIcon(icons.icon("chevron-down" if self._expanded else "chevron-up", size=BUTTON_ICON))

    def _toggle(self) -> None:
        self._expanded = not self._expanded
        self._sync_visibility()

    def _activated(self, item: QListWidgetItem) -> None:
        self.activate(self.list.row(item))


# -------------------------------------------------------------------------------------------------- history


class VersionHistoryDialog(QDialog):
    """Every version of a definition, newest first. ``chosen_version_id`` is set when the user picks "view"."""

    def __init__(self, conn, definition_id: int, *, shown_version_id: int | None = None,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(t("wfd.history.title"))
        self.setModal(True)
        self.setMinimumWidth(640)
        self.chosen_version_id: int | None = None
        versions = list_versions(conn, definition_id)
        numbers = {v.id: v.version_no for v in versions}
        rows = [self._row(v, numbers, shown_version_id) for v in reversed(versions)]
        columns = [
            Column("no", t("wfd.history.col_version"), width=80),
            Column("status", t("wfd.history.col_status"), width=170),
            Column("published", t("wfd.history.col_published"), width=150),
            Column("based_on", t("wfd.history.col_based_on"), width=110),
            Column("notes", t("wfd.history.col_notes"), stretch=True),
        ]
        root = QVBoxLayout(self)
        root.setSpacing(10)
        intro = QLabel(t("wfd.history.intro"))
        intro.setObjectName("muted")
        intro.setWordWrap(True)
        root.addWidget(intro)
        self.view = EntityView(columns, empty_title=t("wfd.history.empty"), accessible_name=t("wfd.history.title"))
        self.view.set_rows(rows)
        self.view.table.setMinimumHeight(180)
        root.addWidget(self.view, 1)
        self.buttons = QDialogButtonBox()
        self.view_button = self.buttons.addButton(t("wfd.history.view"), QDialogButtonBox.ButtonRole.AcceptRole)
        self.view_button.setObjectName("primary")
        self.view_button.setDefault(True)
        self.buttons.addButton(t("common.close"), QDialogButtonBox.ButtonRole.RejectRole)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        root.addWidget(self.buttons)
        self.view.current_id_changed.connect(lambda _id: self._sync())
        self.view.row_activated.connect(lambda _id: self.accept())
        if shown_version_id is not None:
            self.view.select_id(shown_version_id)
        elif rows:
            self.view.table.select_first()
        self._sync()

    @staticmethod
    def _row(version: VersionInfo, numbers: Mapping[int, int], shown: int | None) -> dict[str, object]:
        status = txt.status_label(version.status)
        if version.id == shown:
            status = t("wfd.history.shown", status=status)
        based = numbers.get(version.based_on_version_id) if version.based_on_version_id else None
        return {
            "id": version.id,
            "no": str(version.version_no),
            "status": status,
            "published": fmt_iso_datetime(version.published_at) if version.published_at else t("wfd.history.unpublished"),
            "based_on": t("wfd.history.version_no", number=based) if based is not None else "",
            "notes": txt.short_text(version.notes) if version.notes else "",
        }

    def _sync(self) -> None:
        self.view_button.setEnabled(self.view.current_id() is not None)

    def accept(self) -> None:
        current = self.view.current_id()
        if current is None:
            return
        self.chosen_version_id = current
        super().accept()


__all__ = [
    "ItemPanel", "PlaceholderStack", "StageSummary", "ValidationPanel", "VersionHistoryDialog", "flipped_icon",
    "gate_kind_icon", "kind_icon", "mark_icon",
]
