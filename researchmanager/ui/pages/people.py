"""PeoplePage: the people of the workspace - list, search, detail card, create / edit / archive / restore.

A person is bookkeeping, not an account: no login, and belonging to a project or task is not a permission
(specification section 8). "Archived" is shown as "לא פעיל" (inactive): the person stays in every project, task and
history, and is only refused for NEW assignments. Nothing is ever hard-deleted from here.

Layout (RTL: the list is on the right, the card on the left): toolbar (new / edit / archive-restore, show-inactive,
search), the table (``EntityView``) and a detail card of the selected person. Under the card sits
``extension_area`` - an empty container that a later task fills with the person's work (tasks, projects, workload).
It learns about the selection through ``selected_person_id()`` and two signals: ``person_selected(id | None)``
fires when the selected person CHANGES, ``refreshed()`` fires after every reload (the data may have changed under
the same selection), so an extension re-targets on ``person_selected`` and re-reads on ``refreshed``.

Behaviour
* The page refreshes itself after every mutation, whenever it is shown again and whenever its window is
  re-activated; the selection follows the person id, never a row number, and survives refreshes and sorting.
* Search is the service's (niqqud, final letters, quote/dash variants, bidi marks and case ignored; every word must
  match the name, e-mail, department or role): a hidden column holds exactly that folded text.
* Enter / double-click open the editor (a read-only viewer in a read-only session), Delete archives the selected
  person after a confirmation that explains that references and history are kept, Esc clears the search box.
* Read-only session: viewing and searching work, every mutating control is disabled with the standard tooltip.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QEvent, QObject, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QGuiApplication, QIcon
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from researchmanager.core import people
from researchmanager.core import workspace as ws
from researchmanager.core.classification import name_key
from researchmanager.errors import RMError
from researchmanager.i18n import fmt_iso_datetime, t
from researchmanager.ui import dialogs, icons, theme
from researchmanager.ui.dialogs import StartLabel
from researchmanager.ui.editors.person_editor import PersonEditor, localize_person_error
from researchmanager.ui.widgets.entity_table import Column, EntityView, popup_menu
from researchmanager.ui.widgets.page_scaffold import PageScaffold, master_detail
from researchmanager.ui.widgets.search_box import SearchBox

NAME_MIN_WIDTH = 150  # the name column never gets narrower than this before other columns are dropped
COLUMN_WIDTHS = {"department": 140, "role_title": 130, "email": 190, "status": 95}
# Columns dropped, in this order, when the table is too narrow for all of them (the card shows everything).
DROP_ORDER = ("role_title", "email", "department")
MASTER_MIN_WIDTH = 360
DETAIL_MIN_WIDTH = 300
SEARCH_FIELDS = ("display_name", "email", "department", "role_title")
ICON_SIZE = 16
CONTROL_HEIGHT = 28  # the smallest hit target of any control


def _muted_brush() -> QBrush:
    return QBrush(QColor(theme.current().muted))


def status_text(inactive: bool) -> str:
    return t("people.status.inactive" if inactive else "people.status.active")


def status_icon(inactive: bool) -> QIcon:
    """Icon + (separate) text: the state is never colour alone."""
    th = theme.current()
    return icons.icon("archive", size=ICON_SIZE, color=th.muted) if inactive else icons.icon(
        "circle-check", size=ICON_SIZE, color=th.success
    )


def table_row(row: sqlite3.Row) -> dict[str, Any]:
    """The dict an ``EntityView`` row is built from. ``search`` is the service's folded search text."""
    data = dict(row)
    data["inactive"] = row["archived_at"] is not None
    data["search"] = name_key(" ".join(str(row[c]) for c in SEARCH_FIELDS if row[c]))
    return data


def _cell_decorator(key: str) -> Callable[[dict[str, Any], QTableWidgetItem], None]:
    """Inactive people are dimmed (and say so in the status column); every cell gets its full text as tooltip."""

    def decorate(row: dict[str, Any], item: QTableWidgetItem) -> None:
        if row["inactive"]:
            item.setForeground(_muted_brush())
        if row.get(key):
            item.setToolTip(str(row[key]))  # the raw value: no isolate characters in a copyable tooltip

    return decorate


def _status_cell(row: dict[str, Any], item: QTableWidgetItem) -> None:
    # The cell text is set here (not by a formatter) so that "פעיל" is not part of the searchable text.
    item.setText(status_text(row["inactive"]))
    item.setIcon(status_icon(row["inactive"]))
    if row["inactive"]:
        item.setForeground(_muted_brush())


def build_columns() -> list[Column]:
    return [
        Column("display_name", t("people.col.name"), stretch=True, decorate=_cell_decorator("display_name")),
        Column(
            "department", t("people.col.department"), width=COLUMN_WIDTHS["department"],
            decorate=_cell_decorator("department"),
        ),
        Column(
            "role_title", t("people.col.role"), width=COLUMN_WIDTHS["role_title"],
            decorate=_cell_decorator("role_title"),
        ),
        Column(
            "email", t("people.col.email"), kind="ltr", width=COLUMN_WIDTHS["email"],
            decorate=_cell_decorator("email"),
        ),
        Column(
            "inactive", t("people.col.status"), width=COLUMN_WIDTHS["status"], formatter=lambda _v, _r: "",
            decorate=_status_cell, sort_value=lambda value, _row: int(bool(value)),
        ),
        Column("search", "", width=1, formatter=lambda value, _row: str(value or "")),
    ]


def _value_label(*, ltr: bool = False) -> StartLabel:
    """A selectable, wrapping, plain-text value that hugs the start edge (user text is never read as rich text).

    ``ltr`` marks a Latin value (e-mail, phone): its text starts with a Latin character, so it reads left-to-right
    inside the right-aligned label without any isolate characters that a copy would carry along.
    """
    label = StartLabel()
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    if ltr:
        label.setProperty("rm_ltr", True)
    return label


def _set_value(label: QLabel, text: str | None) -> None:
    """Show *text*, or the muted "not set" note when there is nothing to show."""
    muted = not text
    label.setText(text or t("people.detail.not_set"))
    label.setObjectName("muted" if muted else "")
    label.style().unpolish(label)
    label.style().polish(label)


class PersonDetailCard(QFrame):
    """Read-only card of one person: contact, department, role, notes, notification preferences, state, dates."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("card")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 16, 16, 16)
        outer.setSpacing(10)
        self.placeholder = QLabel(t("people.detail.select_hint"))
        self.placeholder.setObjectName("muted")
        self.placeholder.setWordWrap(True)
        self.placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)
        outer.addWidget(self.placeholder)
        self.content = QWidget()
        outer.addWidget(self.content)
        body = QVBoxLayout(self.content)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(8)
        self.name_label = _value_label()
        self.name_label.setObjectName("subheading")
        body.addWidget(self.name_label)
        status_row = QHBoxLayout()
        status_row.setSpacing(6)
        self.status_icon_label = QLabel()
        status_row.addWidget(self.status_icon_label)
        self.status_label = StartLabel()
        status_row.addWidget(self.status_label)
        status_row.addStretch(1)
        body.addLayout(status_row)
        self.email_label = self._field(body, "people.detail.email", ltr=True)
        self.phone_label = self._field(body, "people.detail.phone", ltr=True)
        self.department_label = self._field(body, "people.detail.department")
        self.role_label = self._field(body, "people.detail.role")
        self.notes_label = self._field(body, "people.detail.notes")
        notify_heading = QLabel(t("people.detail.notify_title"))
        notify_heading.setObjectName("muted")
        body.addWidget(notify_heading)
        self.channels_label = _value_label()
        self.events_label = _value_label()
        body.addWidget(self.channels_label)
        body.addWidget(self.events_label)
        stamps = QGridLayout()  # two short, fixed-length values: a caption beside each is enough
        stamps.setHorizontalSpacing(12)
        stamps.setVerticalSpacing(6)
        body.addLayout(stamps)
        self.created_label = self._stamp(stamps, 0, "people.detail.created")
        self.updated_label = self._stamp(stamps, 1, "people.detail.updated")
        self.show_person(None)

    @staticmethod
    def _field(parent: QVBoxLayout, key: str, *, ltr: bool = False) -> QLabel:
        """A muted caption above its value. Stacked (not side by side) so that the value has the card's whole width
        and wraps at word boundaries: long notes and e-mail addresses stay fully readable at any card width, and
        the card's height always follows from its width."""
        caption = QLabel(t(key))
        caption.setObjectName("muted")
        value = _value_label(ltr=ltr)
        pair = QVBoxLayout()
        pair.setSpacing(2)
        pair.addWidget(caption)
        pair.addWidget(value)
        parent.addLayout(pair)
        return value

    @staticmethod
    def _stamp(grid: QGridLayout, row: int, key: str) -> QLabel:
        caption = QLabel(t(key))
        caption.setObjectName("muted")
        value = _value_label()
        grid.addWidget(caption, row, 0)
        grid.addWidget(value, row, 1)
        grid.setColumnStretch(1, 1)
        return value

    def show_person(self, row: sqlite3.Row | None) -> None:
        """Fill the card from a person row (None shows the "select a person" hint)."""
        self.placeholder.setVisible(row is None)
        self.content.setVisible(row is not None)
        if row is None:
            return
        inactive = row["archived_at"] is not None
        self.name_label.setText(row["display_name"])
        self.status_icon_label.setPixmap(status_icon(inactive).pixmap(ICON_SIZE, ICON_SIZE))
        self.status_label.setText(status_text(inactive))
        _set_value(self.email_label, row["email"])
        _set_value(self.phone_label, row["phone"])
        _set_value(self.department_label, row["department"])
        _set_value(self.role_label, row["role_title"])
        _set_value(self.notes_label, row["notes"])
        prefs = people.notification_prefs(row)
        channels = self._enabled(prefs["channels"], people.NOTIFY_CHANNELS, "people.channel.")
        events = self._enabled(prefs["events"], people.NOTIFY_EVENTS, "people.event.")
        self.channels_label.setText(t("people.detail.channels", value=channels))
        self.events_label.setText(t("people.detail.events", value=events))
        self.created_label.setText(fmt_iso_datetime(row["created_at"]))
        self.updated_label.setText(fmt_iso_datetime(row["updated_at"]))

    @staticmethod
    def _enabled(flags: dict[str, bool], order: tuple[str, ...], prefix: str) -> str:
        names = [t(prefix + key) for key in order if flags[key]]
        return ", ".join(names) if names else t("people.detail.none_enabled")


class PeoplePage(PageScaffold):
    """The People page. ``person_selected(id | None)`` fires when the selected person changes; ``refreshed()`` after
    every reload of the list (see the module docstring for how an extension uses them)."""

    person_selected = Signal(object)
    refreshed = Signal()

    def __init__(self, controller, session: ws.WorkspaceSession, parent: QWidget | None = None) -> None:
        super().__init__(t("nav.people"), session, parent, subtitle=t("people.subtitle"))
        self.controller = controller
        self._announced: int | None = None  # the person last announced through ``person_selected``
        self._build_toolbar()
        self._build_body()
        theme_changed = getattr(controller, "theme_changed", None)
        if theme_changed is not None:
            theme_changed.connect(self.refresh)  # icons are recoloured per theme
        self.refresh()

    # ------------------------------------------------------------------ building
    def _build_toolbar(self) -> None:
        self.new_button = self.add_button(
            t("people.new"), self.new_person, icon="user-plus", primary=True, tooltip=t("people.new_tooltip")
        )
        self.edit_button = self.add_button(
            t("common.edit"), self.edit_selected, icon="pencil", tooltip=t("people.edit_tooltip"),
            condition=self._has_selection,
        )
        self.archive_button = self.add_button(
            t("common.archive"), self.toggle_archive_selected, icon="archive", tooltip=t("people.archive_tooltip"),
            condition=self._has_selection,
        )
        self._fix_archive_button_width()
        self.add_stretch()
        self.show_inactive = QCheckBox(t("people.show_inactive"))
        self.show_inactive.setMinimumHeight(CONTROL_HEIGHT)
        self.show_inactive.toggled.connect(lambda _checked: self.refresh())
        self.add_toolbar_widget(self.show_inactive)
        self.search = SearchBox(t("people.search_placeholder"))
        self.search.setToolTip(t("people.search_tooltip"))
        self.search.setMinimumWidth(160)
        self.search.query_changed.connect(self.apply_search)
        self.add_toolbar_widget(self.search)

    def _fix_archive_button_width(self) -> None:
        """The button reads "archive" or "restore": keep its width (and the toolbar) from jumping."""
        widest = 0
        for text in (t("common.archive"), t("common.restore")):
            self.archive_button.setText(text)
            widest = max(widest, self.archive_button.sizeHint().width())
        self.archive_button.setMinimumWidth(widest)
        self.archive_button.setText(t("common.archive"))

    def _build_body(self) -> None:
        self.view = EntityView(
            build_columns(),
            empty_title=t("people.empty.title"),
            empty_hint=t("people.empty.hint"),
            empty_action=t("people.new"),
            accessible_name=t("people.table_accessible"),
            empty_icon="users",
        )
        table = self.view.table
        table.setColumnHidden(len(self.view.table.columns) - 1, True)  # the folded search text
        self.view.setMinimumWidth(MASTER_MIN_WIDTH)
        self.view.row_activated.connect(self._activate)
        self.view.current_id_changed.connect(self._on_current_changed)
        self.view.context_requested.connect(self._on_context)
        self.view.empty_action_clicked.connect(self._on_empty_action)
        self.count_label = QLabel()
        self.count_label.setObjectName("muted")
        master = QWidget()
        master_layout = QVBoxLayout(master)
        master_layout.setContentsMargins(0, 0, 0, 0)
        master_layout.setSpacing(6)
        master_layout.addWidget(self.view, 1)
        master_layout.addWidget(self.count_label)

        self.card = PersonDetailCard()
        self.extension_area = QWidget()  # filled by a later task (work, projects, workload of the selected person)
        self.extension_area.setObjectName("person_extension_area")
        self.extension_layout = QVBoxLayout(self.extension_area)
        self.extension_layout.setContentsMargins(0, 0, 0, 0)
        self.extension_layout.setSpacing(12)
        side = QWidget()
        side_layout = QVBoxLayout(side)
        side_layout.setContentsMargins(0, 0, 0, 0)
        side_layout.setSpacing(12)
        side_layout.addWidget(self.card)
        side_layout.addWidget(self.extension_area)
        side_layout.addStretch(1)
        self.detail_scroll = QScrollArea()
        self.detail_scroll.setWidgetResizable(True)
        self.detail_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.detail_scroll.setWidget(side)
        self.detail_scroll.setMinimumWidth(DETAIL_MIN_WIDTH)
        self.splitter = master_detail(master, self.detail_scroll, master_share=1, detail_share=0)
        self.body.addWidget(self.splitter, 1)
        for watched in (self.view.table, self.view.table.viewport(), self.search):  # Delete, resize, Esc
            watched.installEventFilter(self)

    # ------------------------------------------------------------------ state
    def selected_person_id(self) -> int | None:
        return self.view.current_id()

    def _has_selection(self) -> bool:
        view = getattr(self, "view", None)  # the toolbar is built (and its guards evaluated) before the table
        return view is not None and view.current_id() is not None

    def _selected_row(self) -> sqlite3.Row | None:
        person_id = self.view.current_id()
        return None if person_id is None else people.get_person(self.session.conn, person_id)

    def _apply_icons(self) -> None:
        """Toolbar icons in the current theme's colours (the primary button's icon is light on the accent colour)."""
        self.new_button.setIcon(icons.icon("user-plus", size=18, color=theme.current().accent_text))
        self.edit_button.setIcon(icons.icon("pencil", size=18))

    def refresh(self) -> None:
        """Reload the people; the selection (by id), the sort order and the search stay."""
        self._apply_icons()
        rows = people.list_people(self.session.conn, include_archived=self.show_inactive.isChecked())
        self.view.set_rows([table_row(r) for r in rows])
        self._after_data_change()
        self.refreshed.emit()

    def _after_data_change(self) -> None:
        self._update_count()
        self._adapt_columns()
        self._sync_selection_state()

    def _update_count(self) -> None:
        table = self.view.table
        total = table.total_count()
        self.count_label.setVisible(total > 0)
        self.detail_scroll.setVisible(total > 0)  # nobody to show a card for: the empty state gets the whole page
        self.count_label.setText(t("widgets.shown_of_total", shown=table.visible_count(), total=total))

    def _on_current_changed(self, person_id: object) -> None:
        self._sync_selection_state()
        if person_id != self._announced:
            self._announced = person_id  # type: ignore[assignment]
            self.person_selected.emit(person_id)

    def _sync_selection_state(self) -> None:
        """Card, archive/restore button and guards follow the selected person (read fresh from the database)."""
        row = self._selected_row()
        self.card.show_person(row)
        self._relayout_detail()
        inactive = row is not None and row["archived_at"] is not None
        self.archive_button.setText(t("common.restore" if inactive else "common.archive"))
        self.archive_button.setIcon(icons.icon("restore" if inactive else "archive", size=18, color=None))
        # The placeholder's button creates the first person (a mutation) - or, when people exist but the search
        # matches none, clears the search, which is viewing and always allowed.
        self.view.set_empty_action_enabled(not self.read_only or self.view.table.total_count() > 0)
        self.refresh_guards()

    def _relayout_detail(self) -> None:
        """Settle the card's layout NOW and make its scroll area re-check the content height.

        Wrapped text makes the card's height depend on its width. Qt resolves a layout change one widget level per
        event-loop turn, and a QScrollArea only re-checks the height of its content when it is resized - so after a
        person with a long note was selected the card stayed squeezed into the old viewport height (the note cut
        off, nothing to scroll), and after a shorter person the scroll range stayed too long. Activating the
        layouts from the inside out removes the lag; the nudge then lets the scroll area see the result.
        """
        for widget in (self.card.content, self.card, self.detail_scroll.widget()):
            layout = widget.layout()
            if layout is not None:
                layout.invalidate()
                layout.activate()
        QApplication.sendEvent(self.detail_scroll, QEvent(QEvent.Type.LayoutRequest))

    def select_person(self, person_id: int) -> bool:
        """Select a person by id (False when that person is not in the list as filtered)."""
        return self.view.select_id(person_id)

    # ------------------------------------------------------------------ search
    def apply_search(self, text: str) -> None:
        """Filter with the service's folding; a selected person who no longer matches is deselected."""
        self.view.apply_filter(name_key(text))
        table = self.view.table
        current = table.current_id()
        if current is not None and current not in table.ids():
            table.clearSelection()
        self._after_data_change()

    def _on_empty_action(self) -> None:
        """The placeholder's button: "clear search" when people exist but none match, else "new person"."""
        if self.view.table.total_count() > 0:
            self.search.clear()
        else:
            self.new_person()

    # ------------------------------------------------------------------ responsive columns
    def _adapt_columns(self) -> None:
        """Hide the less important columns (role, e-mail, department) while the table is too narrow for them."""
        table = self.view.table
        available = table.viewport().width()
        if available < 80:  # not laid out yet
            return
        keys = [c.key for c in table.columns]
        widths = {key: COLUMN_WIDTHS.get("status" if key == "inactive" else key, 0) for key in keys}
        hidden: set[str] = set()
        needed = NAME_MIN_WIDTH + sum(widths[k] for k in keys if k not in ("display_name", "search"))
        for key in DROP_ORDER:
            if needed <= available:
                break
            hidden.add(key)
            needed -= widths[key]
        for index, key in enumerate(keys):
            if key != "search":
                table.setColumnHidden(index, key in hidden)

    def visible_column_keys(self) -> list[str]:
        table = self.view.table
        return [c.key for i, c in enumerate(table.columns) if not table.isColumnHidden(i)]

    # ------------------------------------------------------------------ actions
    def new_person(self) -> None:
        """Open the editor for a new person; on save select the new person (clearing a search that hides them)."""
        if self.read_only:
            return
        saved = self._run_editor(None)
        if saved is None:
            return
        if not self.select_person(saved) and self.search.text():
            self.search.clear()
            self.select_person(saved)

    def edit_selected(self) -> None:
        person_id = self.view.current_id()
        if person_id is not None and not self.read_only:
            self._run_editor(person_id)

    def _activate(self, person_id: int) -> None:
        """Enter / double-click: edit, or (read-only session) the read-only viewer of the same dialog."""
        self._run_editor(person_id)

    def _run_editor(self, person_id: int | None) -> int | None:
        """Show the editor modally; returns the saved person's id (None when cancelled or refused)."""
        try:
            dialog = PersonEditor(self.session, person_id, parent=self)
        except RMError as error:  # the person vanished meanwhile
            dialogs.show_error(self, error)
            self.refresh()
            return None
        accepted = dialog.exec() == QDialog.DialogCode.Accepted
        saved = dialog.saved_id if accepted else None
        dialog.deleteLater()
        self.refresh()
        return saved

    def toggle_archive_selected(self) -> None:
        row = self._selected_row()
        if row is None:
            return
        if row["archived_at"] is None:
            self.archive_selected()
        else:
            self.restore_selected()

    def archive_selected(self) -> None:
        """Archive (make inactive) the selected person after a confirmation that explains what is kept."""
        row = self._selected_row()
        if self.read_only or row is None or row["archived_at"] is not None:
            return
        if not dialogs.confirm(
            self, self._archive_text(row), title=t("people.archive.title"), yes=t("common.archive")
        ):
            return
        self._mutate(people.archive_person, row["id"])

    def restore_selected(self) -> None:
        row = self._selected_row()
        if self.read_only or row is None or row["archived_at"] is None:
            return
        self._mutate(people.restore_person, row["id"])

    def _mutate(self, operation: Callable[..., None], person_id: int) -> None:
        try:
            operation(self.session, person_id)
        except RMError as error:
            dialogs.show_error(self, localize_person_error(error))
        self.refresh()

    def _archive_text(self, row: sqlite3.Row) -> str:
        text = t("people.archive.confirm", name=row["display_name"])
        refs = people.person_references(self.session.conn, row["id"], include_archived=False)
        if refs.projects_total or refs.tasks_total:
            text += "\n\n" + t("people.archive.refs", projects=refs.projects_total, tasks=refs.tasks_total)
        return text

    def copy_email(self, person_id: int) -> bool:
        """Put the person's e-mail on the clipboard (the plain address: no display isolates). False without one."""
        row = people.get_person(self.session.conn, person_id)
        if row is None or not row["email"]:
            return False
        QGuiApplication.clipboard().setText(row["email"])
        return True

    # ------------------------------------------------------------------ context menu
    def context_entries(self, person_id: int | None) -> list[tuple[str, Callable[[], None], bool] | None]:
        """Menu entries for a row (or, with None, for the empty area): label, callback, enabled."""
        writable = not self.read_only
        if person_id is None:
            return [(t("people.new"), self.new_person, writable)]
        row = people.get_person(self.session.conn, person_id)
        if row is None:
            return []
        inactive = row["archived_at"] is not None
        first = (t("common.edit"), self.edit_selected, writable) if writable else (
            t("people.view"), lambda: self._activate(person_id), True
        )
        return [
            first,
            (
                t("common.restore" if inactive else "common.archive"),
                self.toggle_archive_selected,
                writable,
            ),
            None,
            (t("people.menu.copy_email"), lambda: self.copy_email(person_id), bool(row["email"])),
        ]

    def _on_context(self, person_id: object, pos) -> None:
        popup_menu(self, pos, self.context_entries(person_id if isinstance(person_id, int) else None))

    # ------------------------------------------------------------------ Qt events
    def showEvent(self, event) -> None:  # noqa: N802 - Qt override
        super().showEvent(event)
        self.refresh()

    def event(self, event: QEvent) -> bool:
        if event.type() == QEvent.Type.WindowActivate and self.isVisible():
            self.refresh()  # back from another window / a dialog: the data may have changed meanwhile
        return super().event(event)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802 - Qt override
        kind = event.type()
        if watched is self.view.table and kind == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Delete:
            self.archive_selected()
            return True
        if watched is self.search and kind == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Escape:
            if self.search.text():
                self.search.clear()
                return True
        if watched is self.view.table.viewport() and kind == QEvent.Type.Resize:
            self._adapt_columns()
        return super().eventFilter(watched, event)
