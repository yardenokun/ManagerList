"""PersonEditor: the dialog that creates, edits or (read-only) shows one person.

A person is bookkeeping, not an account (no login, no password) and belonging to a project or task grants no
permission (specification section 8). Every rule - what counts as a duplicate, e-mail validation, clean storage -
lives in ``core/people.py``; this dialog only collects the fields, calls the service and shows the service's own
message inline (a duplicate is explained in terms of name + e-mail + department + role).

* Create mode: a new person is always active. Edit mode adds an "active" checkbox: unchecking archives the person
  (references and history stay) after the same confirmation the People page asks for, checking restores. All service
  calls of one save run in ONE transaction, so a refused restore (a duplicate entered meanwhile) leaves the earlier
  field changes unwritten.
* Notification preferences are stored exactly as ``person.notify_json`` keeps them (three channels, eleven events,
  booleans); they sit in a collapsible section, collapsed by default. Opened, the section gets the height its
  fourteen checkboxes need - or, on a screen too short for that, what is left of it, and scrolls. On a short screen
  the rest of the form is made compact first (no intro, a smaller notes box, tighter spacing), so that the buttons
  stay on screen down to about 540 logical pixels of available height; below that the preferences keep a usable
  minimum and the dialog grows beyond the screen.
* Keyboard: the cursor starts in the name field, Tab walks the fields top to bottom and the check boxes right to
  left, Enter on the preferences header opens or closes it (it does not save).
* Read-only session: ``FormDialog(read_only=True)`` - the text fields stay focusable and selectable (read-only, so
  the details can be copied), the check boxes are disabled, only a Close button, nothing written.
"""

from __future__ import annotations

import sqlite3

from PySide6.QtCore import QEvent, QObject, Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QFrame,
    QGridLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QScrollArea,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from researchmanager.core import people
from researchmanager.core.workspace import WorkspaceSession
from researchmanager.database.connection import tx
from researchmanager.errors import RMError, ValidationError
from researchmanager.i18n import t
from researchmanager.ui import dialogs, icons, theme
from researchmanager.ui.dialogs import LtrLineEdit
from researchmanager.ui.widgets.forms import FormDialog
from researchmanager.ui.widgets.people_controls import ContrastCheckBox, literal_markup, local_rules

NOTES_HEIGHT = 76
COMPACT_NOTES_HEIGHT = 48
EVENT_COLUMNS = 3
CONTROL_HEIGHT = 28  # the smallest hit target of any control
NOTIFY_MIN_HEIGHT = 120  # a preferences panel squeezed below this is not usable, so the dialog grows instead
WINDOW_CHROME = 56  # title bar, frame and the taskbar gap that the screen's available height does not account for
DISCLOSURE_GAP = 6  # layout spacing between the preferences header and its panel
FORM_SPACING, COMPACT_FORM_SPACING = 10, 6
DIALOG_SPACING, COMPACT_DIALOG_SPACING = 12, 6


# The preferences header is a toggle, not a pressed button: open or closed shows in its chevron and its description.
DISCLOSURE_RULE = "QToolButton#disclosure:checked { background: transparent; border: 1px solid transparent; }"


def localize_person_error(error: RMError) -> RMError:
    """The error to show for a person: the service's generic ``duplicate_name`` becomes the person-specific
    explanation (a name alone is not an identity; e-mail, department and role tell homonyms apart)."""
    if isinstance(error, ValidationError) and error.code == "duplicate_name":
        return ValidationError("person_duplicate", detail=error.detail)
    return error


def archive_confirmation(session: WorkspaceSession, row: sqlite3.Row) -> str:
    """The question asked before a person becomes inactive: what is kept, and the references that stay.

    Returned as rich text that shows the person's name exactly as typed (a name that looks like HTML is not read as
    HTML), so it can go straight into ``dialogs.confirm``.
    """
    text = t("people.archive.confirm", name=row["display_name"])
    refs = people.person_references(session.conn, row["id"], include_archived=False)
    if refs.projects_total or refs.tasks_total:
        text += "\n\n" + t("people.archive.refs", projects=refs.projects_total, tasks=refs.tasks_total)
    return literal_markup(text)


class _Disclosure(QWidget):
    """A heading button that shows or hides *content* (text-less building block: the caller supplies the texts).

    The header is a checkable tool button, so assistive technology reads whether the section is open; the same
    state is also given as its description. Enter toggles it like Space (it must not reach the dialog's default
    button, which would save the form).
    """

    toggled = Signal(bool)

    def __init__(
        self, title: str, content: QWidget, *, open_text: str, closed_text: str, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self._open_text, self._closed_text = open_text, closed_text
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(DISCLOSURE_GAP)
        self.header = QToolButton()
        self.header.setObjectName("disclosure")
        self.header.setText(title)
        self.header.setAccessibleName(title)
        self.header.setCheckable(True)
        self.header.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.header.setMinimumHeight(30)
        font = self.header.font()
        font.setBold(True)
        self.header.setFont(font)
        self.header.toggled.connect(self.set_expanded)
        self.header.installEventFilter(self)
        layout.addWidget(self.header, 0, Qt.AlignmentFlag.AlignLeading)
        self.content = content
        layout.addWidget(content)
        self._expanded = False
        self.set_expanded(False)

    def is_expanded(self) -> bool:
        return self._expanded

    def set_expanded(self, expanded: bool) -> None:
        changed = expanded != self._expanded
        self._expanded = expanded
        self.content.setVisible(expanded)
        if self.header.isChecked() != expanded:
            self.header.setChecked(expanded)
        # Collapsed: the chevron points to where the content will open (mirrored automatically in RTL).
        self.header.setIcon(icons.icon("chevron-down" if expanded else "chevron-right", size=18))
        self.header.setAccessibleDescription(self._open_text if expanded else self._closed_text)
        if changed:
            self.toggled.emit(expanded)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802 - Qt override
        is_enter = event.type() == QEvent.Type.KeyPress and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
        if watched is self.header and is_enter:
            self.header.click()
            return True
        return super().eventFilter(watched, event)


class PersonEditor(FormDialog):
    """Create (``person_id=None``), edit, or - in a read-only session - view one person.

    ``saved_id`` is the id of the person after a successful save (None before). ``person_id`` must exist
    (``entity_not_found`` is raised otherwise: the caller refreshes its list).
    """

    def __init__(
        self,
        session: WorkspaceSession,
        person_id: int | None = None,
        *,
        parent: QWidget | None = None,
        expand_notifications: bool = False,
    ) -> None:
        row = None
        if person_id is not None:
            row = people.get_person(session.conn, person_id)
            if row is None:
                raise ValidationError("entity_not_found", entity="person", id=person_id)
        read_only = bool(session.read_only)
        if read_only:
            title = t("people.editor.title_view")
        else:
            title = t("people.editor.title_edit" if row is not None else "people.editor.title_new")
        super().__init__(
            title,
            parent=parent,
            save_text=t("common.save" if row is not None else "common.add"),
            read_only=read_only,
            min_width=620,
        )
        self.setStyleSheet(local_rules(theme.current()) + DISCLOSURE_RULE)
        self.session = session
        self.person_id = person_id
        self.saved_id: int | None = None
        self._build_intro(row, read_only)
        self._build_fields()
        self._build_notifications()
        self._measure_heights()
        self.notify_section.toggled.connect(self._fit_notifications)
        self.notify_section.set_expanded(expand_notifications)
        if row is not None:
            self._populate(row)
        if read_only:
            self._make_text_viewable()
        else:
            self.name_edit.setFocus()  # the first thing anybody does is type the name
        self.mark_clean()

    # ------------------------------------------------------------------ building
    def _build_intro(self, row: sqlite3.Row | None, read_only: bool) -> None:
        """The instruction above the form. A viewer has nothing to instruct, so it gets none."""
        self.intro_label = QLabel("" if read_only else t("people.editor.intro_edit" if row else "people.editor.intro_new"))
        self.intro_label.setObjectName("muted")
        self.intro_label.setWordWrap(True)
        self.intro_label.setVisible(bool(self.intro_label.text()))
        self.layout().insertWidget(0, self.intro_label)

    def _build_fields(self) -> None:
        self.name_edit = self._line(QLineEdit(), "people.editor.name", required=True)
        self.email_edit = self._line(LtrLineEdit(), "people.editor.email")
        self.phone_edit = self._line(LtrLineEdit(), "people.editor.phone")
        self.department_edit = self._line(QLineEdit(), "people.editor.department")
        self.role_edit = self._line(QLineEdit(), "people.editor.role")
        notes = QPlainTextEdit()
        notes.setFixedHeight(NOTES_HEIGHT)
        notes.setTabChangesFocus(True)  # Tab leaves the field instead of typing a tab character
        self.notes_edit = self._line(notes, "people.editor.notes")
        self.active_check: QCheckBox | None = None
        if self.person_id is not None:
            self.active_check = ContrastCheckBox(t("people.editor.active"))
            self.active_check.setChecked(True)
            self.add_row(t("people.editor.state"), self.active_check, hint=t("people.editor.active_hint"))

    def _line[W: QWidget](self, widget: W, label_key: str, *, required: bool = False) -> W:
        label = t(label_key)
        widget.setAccessibleName(label)
        self.add_row(label, widget, required=required)
        return widget

    def _build_notifications(self) -> None:
        panel = QWidget()
        grid = QGridLayout(panel)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(6)
        self.channel_checks: dict[str, QCheckBox] = {}
        self.event_checks: dict[str, QCheckBox] = {}
        grid.addWidget(self._caption(t("people.editor.notify_channels")), 0, 0, 1, EVENT_COLUMNS)
        for column, key in enumerate(people.NOTIFY_CHANNELS):
            self.channel_checks[key] = self._check(t(f"people.channel.{key}"))
            grid.addWidget(self.channel_checks[key], 1, column)
        grid.addWidget(self._caption(t("people.editor.notify_events")), 2, 0, 1, EVENT_COLUMNS)
        for index, key in enumerate(people.NOTIFY_EVENTS):
            self.event_checks[key] = self._check(t(f"people.event.{key}"))
            grid.addWidget(self.event_checks[key], 3 + index // EVENT_COLUMNS, index % EVENT_COLUMNS)
        self._apply_prefs(people.default_notification_prefs())
        self.notify_panel = panel
        self.notify_scroll = QScrollArea()  # scrolls only when the screen cannot show the whole panel
        self.notify_scroll.setWidgetResizable(True)
        self.notify_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.notify_scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)  # Tab goes to the boxes, not to an unmarked stop
        self.notify_scroll.setWidget(panel)
        self.notify_section = _Disclosure(
            t("people.editor.notify_title"), self.notify_scroll,
            open_text=t("people.editor.notify_open"), closed_text=t("people.editor.notify_closed"),
        )
        self.add_widget(self.notify_section)

    def _caption(self, text: str) -> QLabel:
        label = QLabel(text)
        label.setObjectName("muted")
        return label

    def _check(self, text: str) -> QCheckBox:
        box = ContrastCheckBox(text)
        self.track(box)
        return box

    def _make_text_viewable(self) -> None:
        """Viewer: the text fields stay focusable and selectable (so the details can be copied) but cannot change.
        ``FormDialog`` disabled them, and a disabled field cannot take keyboard focus."""
        for widget in (self.name_edit, self.email_edit, self.phone_edit, self.department_edit, self.role_edit):
            widget.setEnabled(True)
            widget.setReadOnly(True)
        self.notes_edit.setEnabled(True)
        self.notes_edit.setReadOnly(True)

    # ------------------------------------------------------------------ height of the dialog on short screens
    def _available_height(self) -> int:
        """Height of the screen this dialog is on, without taskbars (a method so tests can pretend other screens)."""
        screen = self.screen()
        return screen.availableGeometry().height() if screen is not None else 10_000

    def _compact(self, on: bool) -> None:
        """Shrink (or restore) everything above the preferences: intro, notes box, spacing."""
        self.intro_label.setVisible(not on and bool(self.intro_label.text()))
        self.notes_edit.setFixedHeight(COMPACT_NOTES_HEIGHT if on else NOTES_HEIGHT)
        self.form.setVerticalSpacing(COMPACT_FORM_SPACING if on else FORM_SPACING)
        self.layout().setSpacing(COMPACT_DIALOG_SPACING if on else DIALOG_SPACING)

    def _settled_height(self) -> int:
        """The dialog's preferred height NOW (Qt resolves nested layouts lazily, so settle them first)."""
        layout = self.layout()
        layout.invalidate()
        layout.activate()
        return self.sizeHint().height()

    def _measure_heights(self) -> None:
        """The dialog's height with the preferences collapsed, normal and compact (measured while it is collapsed)."""
        self._collapsed_height = self._settled_height()
        self._compact(True)
        self._compact_height = self._settled_height()
        self._compact(False)

    def _room_for_preferences(self, compact: bool) -> int:
        used = self._compact_height if compact else self._collapsed_height
        return self._available_height() - used - WINDOW_CHROME - DISCLOSURE_GAP

    def _fit_notifications(self, expanded: bool) -> None:
        """Size the opened preferences panel: the width it needs (so the dialog widens rather than scrolling
        sideways) and its natural height - or what the screen leaves of it, never less than ``NOTIFY_MIN_HEIGHT``.
        When even that does not fit, the rest of the form is made compact first. The dialog grows to its new
        minimum size by itself."""
        compact = False
        if expanded and self._room_for_preferences(False) < NOTIFY_MIN_HEIGHT:
            compact = True
        self._compact(compact)
        if not expanded:
            return
        needed = self.notify_panel.minimumSizeHint().expandedTo(self.notify_panel.sizeHint())
        scroll = self.notify_scroll
        scroll.setMinimumWidth(needed.width() + scroll.verticalScrollBar().sizeHint().width())
        room = self._room_for_preferences(compact)
        scroll.setFixedHeight(max(NOTIFY_MIN_HEIGHT, min(needed.height(), room)))

    # ------------------------------------------------------------------ values
    def _populate(self, row: sqlite3.Row) -> None:
        self.name_edit.setText(row["display_name"])
        self.email_edit.setText(row["email"] or "")
        self.phone_edit.setText(row["phone"] or "")
        self.department_edit.setText(row["department"] or "")
        self.role_edit.setText(row["role_title"] or "")
        self.notes_edit.setPlainText(row["notes"] or "")
        self._apply_prefs(people.notification_prefs(row))
        if self.active_check is not None:
            self.active_check.setChecked(row["archived_at"] is None)

    def _apply_prefs(self, prefs: dict[str, dict[str, bool]]) -> None:
        for key, box in self.channel_checks.items():
            box.setChecked(prefs["channels"][key])
        for key, box in self.event_checks.items():
            box.setChecked(prefs["events"][key])

    def prefs(self) -> dict[str, dict[str, bool]]:
        """The notification preferences as currently ticked."""
        return {
            "channels": {key: box.isChecked() for key, box in self.channel_checks.items()},
            "events": {key: box.isChecked() for key, box in self.event_checks.items()},
        }

    def fields(self) -> dict[str, str]:
        """The editable person columns as typed (the service cleans and validates them)."""
        return {
            "display_name": self.name_edit.text(),
            "email": self.email_edit.text(),
            "phone": self.phone_edit.text(),
            "department": self.department_edit.text(),
            "role_title": self.role_edit.text(),
            "notes": self.notes_edit.toPlainText(),
        }

    # ------------------------------------------------------------------ saving
    def accept(self) -> None:
        """Save - after the same question the People page asks before it makes somebody inactive."""
        if not self.read_only and self._would_archive() and not self._confirm_archive():
            return
        super().accept()

    def _would_archive(self) -> bool:
        """True when saving now would turn an active person inactive (and the form is otherwise saveable)."""
        if self.active_check is None or self.active_check.isChecked() or not self.name_edit.text().strip():
            return False
        row = people.get_person(self.session.conn, self.person_id)
        return row is not None and row["archived_at"] is None

    def _confirm_archive(self) -> bool:
        row = people.get_person(self.session.conn, self.person_id)
        return row is None or dialogs.confirm(
            self, archive_confirmation(self.session, row), title=t("people.archive.title"), yes=t("common.archive")
        )

    def perform_save(self) -> None:
        """Run the service calls in one transaction; a refusal is shown inline and nothing is written."""
        self.session.require_writable()
        try:
            with tx(self.session.conn):
                self.saved_id = self._create() if self.person_id is None else self._update(self.person_id)
        except ValidationError as error:
            self._focus_offender(error)
            shown = localize_person_error(error)
            if shown is error:
                raise
            raise shown from error

    def _create(self) -> int:
        values = self.fields()
        prefs = self.prefs()
        return people.create_person(
            self.session,
            values.pop("display_name"),
            **values,
            notify=None if prefs == people.default_notification_prefs() else prefs,
        )

    def _update(self, person_id: int) -> int:
        session = self.session
        row = people.get_person(session.conn, person_id)
        if row is None:
            raise ValidationError("entity_not_found", entity="person", id=person_id)
        people.update_person(session, person_id, self.fields())
        prefs = self.prefs()
        if prefs != people.notification_prefs(row):
            people.set_notification_prefs(session, person_id, prefs)
        wants_active = self.active_check is None or self.active_check.isChecked()
        if wants_active and row["archived_at"] is not None:
            people.restore_person(session, person_id)  # after the update: the duplicate check sees the new values
        elif not wants_active and row["archived_at"] is None:
            people.archive_person(session, person_id)
        return person_id

    def _focus_offender(self, error: ValidationError) -> None:
        """Put the cursor in the field a service refusal is about (``too_long`` does not name it in the message)."""
        by_field: dict[str, QWidget] = {
            "name": self.name_edit,
            "email": self.email_edit,
            "phone": self.phone_edit,
            "department": self.department_edit,
            "role_title": self.role_edit,
            "notes": self.notes_edit,
        }
        target = self.name_edit if error.code == "duplicate_name" else by_field.get(str(error.params.get("field")))
        if target is None:
            return
        target.setFocus()
        if isinstance(target, QLineEdit):
            target.selectAll()
