"""ChoicesEditor: the ordered options of a choice / multichoice field (add, rename, recolour, reorder, archive).

The editor works on a DRAFT list: nothing is written while the user edits. The field dialog applies the draft in one
transaction when it is saved (``apply_choice_changes``), so Cancel really cancels and a failure leaves no half state.

Rules mirrored from the service (``core.worktypes``), each also enforced there:

* option labels are unique among the live options, never blank and at most ``NAME_MAX`` characters;
* an option that was ever saved is never deleted: it moves to the archive ("בארכיון", dimmed) and stays on the
  records that hold it; it can be restored (placed last). Only an option that was added in this session and never
  saved can simply be removed;
* an archived option keeps the label and colour it had (they are frozen), so archiving discards pending edits of it.
"""

from __future__ import annotations

import itertools
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from PySide6.QtCore import QEvent, QObject, QSize, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QKeyEvent, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from researchmanager.core import store
from researchmanager.core import worktypes as wt
from researchmanager.core.worktypes import ChoiceSpec
from researchmanager.core.workspace import WorkspaceSession
from researchmanager.errors import ValidationError
from researchmanager.i18n import t
from researchmanager.ui import icons, theme
from researchmanager.ui.widgets.metadata_inputs import chip_icon, option_label
from researchmanager.ui.widgets.swatches import PALETTE

TOKEN_ROLE = Qt.ItemDataRole.UserRole
ROW_HEIGHT = 30


@dataclass
class DraftChoice:
    """One option in the editor. ``choice_id`` is ``None`` until the option has been saved."""

    token: int
    label: str
    color: str | None
    archived: bool = False
    choice_id: int | None = None
    saved_label: str | None = None
    saved_color: str | None = None
    saved_archived: bool = False

    @classmethod
    def from_spec(cls, token: int, spec: ChoiceSpec) -> DraftChoice:
        return cls(
            token, spec.label, spec.color, spec.archived, spec.id, spec.label, spec.color, spec.archived
        )

    @property
    def is_new(self) -> bool:
        return self.choice_id is None


# ======================================================================================================== applying


@dataclass
class _Step:
    """One label change of a saved option: restore it (it comes back under ``target``) or rename it to ``target``."""

    choice_id: int
    target: str
    restore: bool


def _holds(live: dict[int, str], label: str, *, exclude: int) -> bool:
    """True when a live option other than ``exclude`` holds ``label`` (uniqueness is by normalised label)."""
    key = store.norm(label)
    return any(other != exclude and store.norm(text) == key for other, text in live.items())


def _plan(saved: Sequence[DraftChoice], live: dict[int, str]) -> list[_Step]:
    """The restores and renames a draft asks for. A restored option comes back with the label it was archived under;
    a rename on top of that is a second step."""
    steps: list[_Step] = []
    for d in saved:
        choice_id = int(d.choice_id)  # type: ignore[arg-type]
        if d.archived:
            continue
        if d.saved_archived:
            steps.append(_Step(choice_id, str(d.saved_label), restore=True))
            if d.label != d.saved_label:
                steps.append(_Step(choice_id, d.label, restore=False))
        elif d.label != live.get(choice_id):
            steps.append(_Step(choice_id, d.label, restore=False))
    return steps


def _can_run(step: _Step, live: dict[int, str]) -> bool:
    """A step may run once nobody else holds its label (a rename also needs the option to be live again)."""
    return (step.restore or step.choice_id in live) and not _holds(live, step.target, exclude=step.choice_id)


def _run(session: WorkspaceSession, step: _Step, live: dict[int, str]) -> None:
    if step.restore:
        wt.restore_choice(session, step.choice_id)
    else:
        wt.rename_choice(session, step.choice_id, step.target)
    live[step.choice_id] = step.target


def _park(session: WorkspaceSession, choice_id: int, live: dict[int, str], avoid: set[str]) -> None:
    """Give a live option a label that nobody holds or wants, so the option that waits for its label can move."""
    number = 1
    while True:
        candidate = f"~{choice_id}~{number}"
        if store.norm(candidate) not in avoid and not _holds(live, candidate, exclude=choice_id):
            break
        number += 1
    wt.rename_choice(session, choice_id, candidate)
    live[choice_id] = candidate


def _waits_for_a_mover(step: _Step, steps: Sequence[_Step], live: dict[int, str]) -> bool:
    """True when the option that holds ``step``'s label is itself going to be renamed (the steps wait in a circle
    or a chain, as opposed to an option that keeps its label for good)."""
    movers = {other.choice_id for other in steps if not other.restore}
    key = store.norm(step.target)
    return any(other in movers and store.norm(text) == key for other, text in live.items() if other != step.choice_id)


def _relabel(session: WorkspaceSession, saved: Sequence[DraftChoice], live: dict[int, str]) -> None:
    """Restore and rename the saved options so that every intermediate state keeps the labels unique.

    The draft only guarantees that the FINAL labels are unique ("רמה 1" / "רמה 2" becoming "רמה 2" / "רמה 3", two
    options swapping names, a restored option taking the label a renamed one has just given up). The service checks
    every single call, so a step waits until nobody holds its label any more. When steps wait for each other in a
    circle (a swap) one option is parked under a temporary label first - the only case that leaves such a label in
    the history. A label that stays taken for good (the options changed behind the dialog's back) is not worked
    around: the step runs and the service names the conflict.
    """
    steps = _plan(saved, live)
    avoid = {store.norm(d.label) for d in saved} | {store.norm(d.saved_label or "") for d in saved}
    parked: set[int] = set()
    while steps:
        ready = next((step for step in steps if _can_run(step, live)), None)
        if ready is not None:
            steps.remove(ready)
            _run(session, ready, live)
            continue
        parkable = next(
            (
                step for step in steps
                if not step.restore and step.choice_id in live and step.choice_id not in parked
                and _waits_for_a_mover(step, steps, live)
            ),
            None,
        )  # fmt: skip
        if parkable is None:
            _run(session, steps.pop(0), live)  # the service refuses it with the real reason
            continue
        _park(session, parkable.choice_id, live, avoid)
        parked.add(parkable.choice_id)


def apply_choice_changes(
    session: WorkspaceSession, field_id: int, drafts: Sequence[DraftChoice]
) -> dict[int, int]:
    """Write the draft to the field with the service calls; returns ``{token: choice id}`` (new options included).

    Call it inside a transaction: the first service error propagates and the caller rolls everything back. Order:
    archive (frees labels), restore and rename (``_relabel``: in an order that never collides, parking a label when
    options swap names), add, recolour, and finally the order of the live options.
    """
    ids = {d.token: d.choice_id for d in drafts if d.choice_id is not None}
    saved = [d for d in drafts if d.choice_id is not None]
    for d in saved:
        if d.archived and not d.saved_archived:
            wt.archive_choice(session, d.choice_id)
    live = {c.id: c.label for c in wt.list_choices(session.conn, field_id)}
    _relabel(session, saved, live)
    for d in drafts:
        if d.choice_id is None and not d.archived:
            ids[d.token] = wt.add_choice(session, field_id, d.label, color=d.color)
    for d in saved:
        if not d.archived and d.color != d.saved_color:
            wt.recolor_choice(session, d.choice_id, d.color)
    live_ids = [ids[d.token] for d in drafts if not d.archived]
    if live_ids:
        wt.reorder_choices(session, field_id, live_ids)
    return ids


# ======================================================================================================== the editor


class _EnterGuard(QObject):
    """Event filter: Enter in the "new option" field adds the option and must NOT reach the dialog's Save button."""

    def __init__(self, owner: QWidget, on_enter: Callable[[], None]) -> None:
        super().__init__(owner)
        self._on_enter = on_enter

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802 - Qt override
        if event.type() == QEvent.Type.KeyPress and isinstance(event, QKeyEvent):
            if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                self._on_enter()
                return True
        return False


class ChoicesEditor(QWidget):
    """Ordered list of options with add / rename / recolour / reorder / archive. ``changed`` fires on every edit."""

    changed = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._tokens = itertools.count(1)
        self._drafts: list[DraftChoice] = []
        self._read_only = False
        self._rebuilding = False
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(8)
        title = QLabel(t("fielddlg.choices_title"))
        title.setObjectName("subheading")
        root.addWidget(title)
        hint = QLabel(t("fielddlg.choices_hint"))
        hint.setObjectName("muted")
        hint.setWordWrap(True)
        root.addWidget(hint)
        root.addLayout(self._build_add_row())
        self.list = QListWidget()
        self.list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.list.setEditTriggers(
            QAbstractItemView.EditTrigger.EditKeyPressed | QAbstractItemView.EditTrigger.DoubleClicked
        )
        self.list.setMinimumHeight(130)
        self.list.setAccessibleName(t("fielddlg.choices_title"))
        self.list.itemSelectionChanged.connect(self._refresh_buttons)
        self.list.itemChanged.connect(self._on_item_edited)
        root.addWidget(self.list, 1)
        root.addLayout(self._build_buttons())
        self.error_label = QLabel()
        self.error_label.setObjectName("error")
        self.error_label.setTextFormat(Qt.TextFormat.PlainText)
        self.error_label.setWordWrap(True)
        self.error_label.setVisible(False)
        root.addWidget(self.error_label)
        self._install_shortcuts()
        self._refresh_buttons()

    def minimumSizeHint(self) -> QSize:  # noqa: N802 - Qt override
        """The layout's minimum, raised to the height its wrapped texts really need at that width (a box layout
        reports the minimum of a word-wrapped label as one line, so the list would be painted under the buttons)."""
        hint = super().minimumSizeHint()
        layout = self.layout()
        if layout is not None and layout.hasHeightForWidth():
            hint.setHeight(max(hint.height(), layout.totalHeightForWidth(hint.width())))
        return hint

    # ------------------------------------------------------------------ construction
    def _build_add_row(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(8)
        self.input = QLineEdit()
        self.input.setPlaceholderText(t("fielddlg.choice_placeholder"))
        self.input.setAccessibleName(t("fielddlg.choice_placeholder"))
        self.input.textChanged.connect(lambda _text: self.clear_error())
        self._guard = _EnterGuard(self, self._add_from_input)
        self.input.installEventFilter(self._guard)
        row.addWidget(self.input, 1)
        self.add_button = QPushButton(t("common.add"))
        self.add_button.setIcon(icons.icon("plus", size=18, color=None))
        self.add_button.setAutoDefault(False)
        self.add_button.clicked.connect(self._add_from_input)
        row.addWidget(self.add_button)
        return row

    def _build_buttons(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(6)
        self.rename_button = self._button(row, "fielddlg.choice_rename", "pencil", self._rename_selected)
        self.color_button = self._button(row, "fielddlg.choice_color", "tag", self._show_color_menu)
        self.up_button = self._button(
            row, "fielddlg.choice_up", "arrow-up", lambda: self._move_selected(-1), icon_only=True
        )
        self.down_button = self._button(
            row, "fielddlg.choice_down", "arrow-down", lambda: self._move_selected(1), icon_only=True
        )
        self.archive_button = self._button(row, "common.archive", "archive", self._toggle_selected)
        row.addStretch(1)
        return row

    def _button(
        self, row: QHBoxLayout, key: str, icon: str, slot: Callable[[], None], *, icon_only: bool = False
    ) -> QPushButton:
        button = QPushButton("" if icon_only else t(key))
        button.setIcon(icons.icon(icon, size=18, color=None))
        button.setAutoDefault(False)  # inside a dialog Enter must keep meaning "save", not the last button clicked
        if icon_only:
            button.setToolTip(t(key))
            button.setAccessibleName(t(key))
            button.setFixedWidth(42)
        button.clicked.connect(lambda _checked=False: slot())
        row.addWidget(button)
        return button

    def _install_shortcuts(self) -> None:
        for sequence, slot in (
            (QKeySequence(Qt.Key.Key_Delete), self._toggle_selected),
            (QKeySequence(Qt.Modifier.ALT | Qt.Key.Key_Up), lambda: self._move_selected(-1)),
            (QKeySequence(Qt.Modifier.ALT | Qt.Key.Key_Down), lambda: self._move_selected(1)),
        ):
            shortcut = QShortcut(sequence, self.list)
            shortcut.setContext(Qt.ShortcutContext.WidgetShortcut)
            shortcut.activated.connect(slot)

    # ------------------------------------------------------------------ data
    def set_choices(self, specs: Sequence[ChoiceSpec]) -> None:
        """Load the saved options (archived ones included, as the service lists them: live first)."""
        self._drafts = [DraftChoice.from_spec(next(self._tokens), spec) for spec in specs]
        self._normalize()
        self.clear_error()
        self._rebuild(None)

    def drafts(self) -> list[DraftChoice]:
        """Every option in display order: live ones in their order, then the archived ones."""
        return list(self._drafts)

    def live_drafts(self) -> list[DraftChoice]:
        return [d for d in self._drafts if not d.archived]

    def draft(self, token: int) -> DraftChoice | None:
        return next((d for d in self._drafts if d.token == token), None)

    def selected_token(self) -> int | None:
        item = self.list.currentItem()
        return int(item.data(TOKEN_ROLE)) if item is not None and item.isSelected() else None

    def select_token(self, token: int | None) -> None:
        for row in range(self.list.count()):
            if self.list.item(row).data(TOKEN_ROLE) == token:
                self.list.setCurrentRow(row)
                return

    def error_text(self) -> str:
        return self.error_label.text()

    def set_error(self, text: str) -> None:
        self.error_label.setText(text)
        self.error_label.setVisible(bool(text))

    def clear_error(self) -> None:
        self.set_error("")

    def set_read_only(self, read_only: bool) -> None:
        self._read_only = read_only
        self.input.setEnabled(not read_only)
        self.add_button.setEnabled(not read_only)
        self._rebuild(self.selected_token())

    # ------------------------------------------------------------------ edits (public so tests and hosts can drive them)
    def add_choice(self, label: str) -> bool:
        """Append a live option. False (with the reason shown) when the label is blank, too long or taken."""
        text = self._checked_label(label)
        if text is None:
            return False
        draft = DraftChoice(next(self._tokens), text, None)
        self._drafts.append(draft)
        self._normalize()
        self.clear_error()
        self._rebuild(draft.token)
        self.changed.emit()
        return True

    def rename_choice(self, token: int, label: str) -> bool:
        draft = self.draft(token)
        if draft is None or draft.archived:
            return False
        text = self._checked_label(label, exclude=token)
        if text is None:
            self._rebuild(token)
            return False
        if text != draft.label:
            draft.label = text
            self.changed.emit()
        self.clear_error()
        self._rebuild(token)
        return True

    def recolor_choice(self, token: int, color: str | None) -> bool:
        draft = self.draft(token)
        if draft is None or draft.archived:
            return False
        if draft.color != color:
            draft.color = color
            self.changed.emit()
        self._rebuild(token)
        return True

    def move_choice(self, token: int, delta: int) -> bool:
        """Move a live option up (-1) or down (+1) among the live options."""
        live = self.live_drafts()
        draft = self.draft(token)
        if draft is None or draft.archived:
            return False
        target = live.index(draft) + delta
        if not 0 <= target < len(live):
            return False
        other = live[target]
        a, b = self._drafts.index(draft), self._drafts.index(other)
        self._drafts[a], self._drafts[b] = other, draft
        self._rebuild(token)
        self.changed.emit()
        return True

    def toggle_archive(self, token: int) -> bool:
        """Live saved -> archive; archived -> restore (placed last); live never-saved -> remove."""
        draft = self.draft(token)
        if draft is None:
            return False
        if draft.archived:
            return self._restore(draft)
        if draft.is_new:
            self._drafts.remove(draft)
            self._rebuild(None)
        else:
            draft.archived = True
            draft.label, draft.color = str(draft.saved_label), draft.saved_color  # frozen while archived
            self._normalize()
            self._rebuild(token)
        self.clear_error()
        self.changed.emit()
        return True

    def _restore(self, draft: DraftChoice) -> bool:
        if self._label_taken(draft.label, exclude=draft.token):
            self.set_error(t("error.duplicate_name"))
            return False
        draft.archived = False
        self._drafts.remove(draft)
        self._drafts.append(draft)
        self._normalize()
        self.clear_error()
        self._rebuild(draft.token)
        self.changed.emit()
        return True

    # ------------------------------------------------------------------ checks
    def _label_taken(self, label: str, *, exclude: int | None = None) -> bool:
        key = store.norm(label)
        return any(d.token != exclude and not d.archived and store.norm(d.label) == key for d in self._drafts)

    def _checked_label(self, label: str, *, exclude: int | None = None) -> str | None:
        text = label.strip()
        if not text:
            self.set_error(t("fielddlg.choice_blank"))
        elif len(text) > wt.NAME_MAX:
            self.set_error(ValidationError("too_long", limit=wt.NAME_MAX).user_message())
        elif self._label_taken(text, exclude=exclude):
            self.set_error(t("error.duplicate_name"))
        else:
            return text
        return None

    def _normalize(self) -> None:
        """Live options first, archived ones after them (stable: relative order is kept)."""
        self._drafts = [d for d in self._drafts if not d.archived] + [d for d in self._drafts if d.archived]

    # ------------------------------------------------------------------ view
    def _rebuild(self, select: int | None) -> None:
        self._rebuilding = True
        try:
            self.list.clear()
            muted = QBrush(QColor(theme.current().muted))
            for draft in self._drafts:
                item = QListWidgetItem(option_label(draft.label, draft.archived))
                item.setToolTip(item.text())  # a long label is elided in a narrow list: the tooltip has all of it
                item.setIcon(chip_icon(draft.color))
                item.setData(TOKEN_ROLE, draft.token)
                item.setSizeHint(QSize(0, ROW_HEIGHT))
                flags = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
                if draft.archived:
                    item.setForeground(muted)
                elif not self._read_only:
                    flags |= Qt.ItemFlag.ItemIsEditable
                item.setFlags(flags)
                self.list.addItem(item)
            self.select_token(select)
        finally:
            self._rebuilding = False
        self._refresh_buttons()

    def _refresh_buttons(self) -> None:
        token = self.selected_token()
        draft = self.draft(token) if token is not None else None
        live = self.live_drafts()
        editable = draft is not None and not draft.archived and not self._read_only
        self.rename_button.setEnabled(editable)
        self.color_button.setEnabled(editable)
        position = live.index(draft) if editable and draft in live else -1
        self.up_button.setEnabled(editable and position > 0)
        self.down_button.setEnabled(editable and 0 <= position < len(live) - 1)
        self.archive_button.setEnabled(draft is not None and not self._read_only)
        if draft is None or (not draft.archived and not draft.is_new):
            self.archive_button.setText(t("common.archive"))
            self.archive_button.setIcon(icons.icon("archive", size=18, color=None))
        elif draft.archived:
            self.archive_button.setText(t("common.restore"))
            self.archive_button.setIcon(icons.icon("restore", size=18, color=None))
        else:
            self.archive_button.setText(t("fielddlg.choice_remove"))
            self.archive_button.setIcon(icons.icon("x", size=18, color=None))

    # ------------------------------------------------------------------ user actions
    def _add_from_input(self) -> None:
        if self._read_only:
            return
        if self.add_choice(self.input.text()):
            self.input.clear()
        self.input.setFocus()

    def _rename_selected(self) -> None:
        item = self.list.currentItem()
        if item is not None and bool(item.flags() & Qt.ItemFlag.ItemIsEditable):
            self.list.editItem(item)

    def _on_item_edited(self, item: QListWidgetItem) -> None:
        """Inline rename (F2 / double click). The item is fixed in place: rebuilding the list from inside its own
        ``itemChanged`` signal would delete the item that is still being committed."""
        if self._rebuilding:
            return
        draft = self.draft(int(item.data(TOKEN_ROLE)))
        if draft is None or draft.archived:
            return
        text = self._checked_label(item.text(), exclude=draft.token)
        self._rebuilding = True
        try:
            if text is None:
                item.setText(draft.label)  # refused: show the old label again (the reason is under the list)
            else:
                item.setText(text)
                self.clear_error()
                if text != draft.label:
                    draft.label = text
                    self.changed.emit()
            item.setToolTip(item.text())
        finally:
            self._rebuilding = False

    def _move_selected(self, delta: int) -> None:
        token = self.selected_token()
        if token is not None and not self._read_only:
            self.move_choice(token, delta)

    def _toggle_selected(self) -> None:
        token = self.selected_token()
        if token is not None and not self._read_only:
            self.toggle_archive(token)

    def _show_color_menu(self) -> None:
        token = self.selected_token()
        if token is None or self._read_only:
            return
        menu = self.color_menu(token)
        menu.exec(self.color_button.mapToGlobal(self.color_button.rect().bottomLeft()))

    def color_menu(self, token: int) -> QMenu:
        """The colour menu for one option: "no colour" plus the curated palette (names are Hebrew)."""
        menu = QMenu(self)
        entries = [(t("color.none"), None), *((t(key), hex_color) for hex_color, key in PALETTE)]
        for name, color in entries:
            action = menu.addAction(chip_icon(color), name)
            action.triggered.connect(lambda _checked=False, c=color: self.recolor_choice(token, c))
        return menu
