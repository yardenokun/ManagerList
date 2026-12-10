"""People page and person editor: driven like a user (typing, clicking, keys, context menu) on real sessions.

Every modal dialog (confirmations, error boxes, the editor's ``exec``) is replaced by a scripted answer queue, so
nothing can hang on a real modal box. The database is checked through the services after each action.
"""

from __future__ import annotations

import gc
import shutil

import pytest
from PySide6.QtCore import QEvent, QPoint, Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QApplication, QLabel

import researchmanager.ui.pages.people as people_page
import uicheck
from researchmanager.core import people, store
from researchmanager.core import workspace as ws
from researchmanager.core.classification import NAME_MAX
from researchmanager.errors import ReadOnlyWorkspace, ValidationError
from researchmanager.i18n import fmt_iso_datetime, strip_isolates, t
from researchmanager.ui import dialogs, theme
from researchmanager.ui.editors.person_editor import (
    NOTIFY_MIN_HEIGHT,
    WINDOW_CHROME,
    PersonEditor,
    localize_person_error,
)
from researchmanager.ui.pages.people import PeoplePage, PersonDetailCard

LRI = "⁦"


# ------------------------------------------------------------------------------------------------ scaffolding


class Script:
    """Scripted modal answers and a record of everything the page showed."""

    def __init__(self, monkeypatch) -> None:
        self.confirms: list[bool] = []
        self.confirm_calls: list[tuple[str, dict]] = []
        self.errors: list[str] = []
        self.editor_action = None
        self.editors: list[PersonEditor] = []
        monkeypatch.setattr(dialogs, "confirm", self._confirm)
        monkeypatch.setattr(dialogs, "info", lambda parent, text, **kw: pytest.fail(f"unexpected info: {text}"))
        monkeypatch.setattr(dialogs, "warn", lambda parent, text, **kw: pytest.fail(f"unexpected warn: {text}"))
        monkeypatch.setattr(dialogs, "choose", lambda *a, **k: pytest.fail("unexpected choose"))
        monkeypatch.setattr(dialogs, "show_error", self._error)
        monkeypatch.setattr(PersonEditor, "exec", lambda dialog: self._exec(dialog))

    def _confirm(self, parent, text, **kwargs) -> bool:
        self.confirm_calls.append((text, kwargs))
        return self.confirms.pop(0) if self.confirms else False

    def _error(self, parent, error, **kwargs) -> None:
        self.errors.append(error.user_message() if hasattr(error, "user_message") else str(error))

    def _exec(self, dialog: PersonEditor) -> int:
        self.editors.append(dialog)
        if self.editor_action is None:
            pytest.fail("the editor was opened but no action was scripted")
        self.editor_action(dialog)
        return int(dialog.result())


@pytest.fixture(autouse=True)
def script(monkeypatch) -> Script:
    return Script(monkeypatch)


@pytest.fixture(autouse=True)
def collect_garbage():
    """Finished tests must not leave their pages and dialogs alive: the app switches Python's automatic GC off (it
    collects from a GUI timer that tests never wait for), and ``deleteLater`` only deletes when a loop runs. Every
    live widget makes each later theme application (the ``controller`` fixture's) slower, so a test file of this
    size would otherwise take minutes."""
    yield
    for _ in range(2):
        gc.collect()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


@pytest.fixture(scope="module")
def template_workspace(tmp_path_factory):
    """One empty (unseeded) workspace, built once; every test works on its own copy (creating one is slow)."""
    path = tmp_path_factory.mktemp("people-template") / "template.rmdb"
    ws.create_workspace(path, "מחלקת מחקר", actor="tester", seed=None)
    return path


@pytest.fixture
def new_workspace(template_workspace, tmp_path):
    counter = {"n": 0}

    def make() -> object:
        counter["n"] += 1
        target = tmp_path / f"people{counter['n']}.rmdb"
        shutil.copyfile(template_workspace, target)
        return target

    return make


@pytest.fixture
def bare_session(new_workspace):
    session = ws.open_workspace(new_workspace(), read_only=False, actor="בודק")
    yield session
    session.close()


@pytest.fixture
def make_page(controller, qtbot):
    def make(session) -> PeoplePage:
        page = PeoplePage(controller, session)
        qtbot.addWidget(page)
        page.resize(1100, 700)
        page.show()
        QApplication.processEvents()
        return page

    return make


@pytest.fixture
def page(make_page, bare_session) -> PeoplePage:
    return make_page(bare_session)


@pytest.fixture
def ro_world(controller, new_workspace):
    """A read-only session on a workspace that has two people (one archived) and the ids of both."""
    path = new_workspace()
    writer = ws.open_workspace(path, read_only=False, actor="בודק")
    active = people.create_person(writer, "דנה כהן", email="dana@lab.example", department="מחקר")
    archived = people.create_person(writer, "אבי לוי")
    people.archive_person(writer, archived)
    writer.close()
    session = ws.open_workspace(path, read_only=True, actor="בודק")
    yield session, active, archived
    session.close()


def add(session, name: str, **fields) -> int:
    return people.create_person(session, name, **fields)


def audit_count(session) -> int:
    return session.conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0]


def person_ops(session, person_id: int) -> list[str]:
    rows = session.conn.execute(
        "SELECT operation FROM audit_log WHERE entity_kind = 'person' AND entity_id = ? ORDER BY id", (person_id,)
    )
    return [r["operation"] for r in rows]


def person(session, person_id: int):
    return people.get_person(session.conn, person_id)


def column(page: PeoplePage, key: str) -> int:
    return [c.key for c in page.view.table.columns].index(key)


def cell(page: PeoplePage, person_id: int, key: str) -> str:
    table = page.view.table
    return table.item(table.row_of(person_id), column(page, key)).text()


def names(page: PeoplePage) -> list[str]:
    table = page.view.table
    return [table.item(r, 0).text() for r in range(table.rowCount()) if not table.isRowHidden(r)]


def fill(dialog: PersonEditor, **values: str) -> None:
    widgets = {
        "name": dialog.name_edit, "email": dialog.email_edit, "phone": dialog.phone_edit,
        "department": dialog.department_edit, "role": dialog.role_edit,
    }
    for key, value in values.items():
        if key == "notes":
            dialog.notes_edit.setPlainText(value)
        else:
            widgets[key].setText(value)


def attach_work(session, person_id: int) -> None:
    """The person leads a project and owns a task (so archiving has references to keep)."""
    project = store.insert(session, "project", {"name": "פרויקט א", "name_norm": store.norm("פרויקט א")}, kind="project")
    task = store.insert(session, "task", {"title": "משימה א", "title_norm": store.norm("משימה א")}, kind="task")
    now = "2026-01-01T00:00:00Z"
    session.conn.execute(
        "INSERT INTO project_member (project_id, person_id, role, created_at) VALUES (?, ?, 'leader', ?)",
        (project, person_id, now),
    )
    session.conn.execute(
        "INSERT INTO task_member (task_id, person_id, role, created_at) VALUES (?, ?, 'owner', ?)",
        (task, person_id, now),
    )


def search(page: PeoplePage, text: str) -> None:
    page.search.setText(text)
    page.search.flush()


def accept_with(**values: str):
    """An editor script: type *values* and press the save button."""

    def action(dialog: PersonEditor) -> None:
        fill(dialog, **values)
        dialog.save_button.click()

    return action


def cancel(dialog: PersonEditor) -> None:
    dialog.reject()


# ------------------------------------------------------------------------------------------------ editor: create


def test_editor_requires_a_name_and_writes_nothing(bare_session, qtbot):
    dialog = PersonEditor(bare_session)
    qtbot.addWidget(dialog)
    dialog.show()
    before = audit_count(bare_session)
    for blank in ("", "   ", "‎‏"):  # empty, spaces, only invisible bidi marks
        dialog.name_edit.setText(blank)
        dialog.save_button.click()
        assert dialog.error_label.isVisible() and dialog.error_label.text() == t("error.required")
    assert dialog.saved_id is None and dialog.result() == 0
    assert people.list_people(bare_session.conn, include_archived=True) == [] and audit_count(bare_session) == before
    assert dialog.form.labelForField(dialog.name_edit).text() == t("form.required_label", label=t("people.editor.name"))


def test_editor_creates_person_with_all_fields(bare_session, qtbot):
    dialog = PersonEditor(bare_session)
    qtbot.addWidget(dialog)
    assert dialog.windowTitle() == t("people.editor.title_new") and dialog.active_check is None
    fill(
        dialog, name="  דנה   כהן ", email=" Dana.Cohen@Lab.example ", phone="050-1234567",
        department="מחקר ופיתוח", role="חוקרת בכירה", notes="שורה ראשונה\r\nשורה שנייה",
    )
    dialog.save_button.click()
    assert dialog.result() == dialog.DialogCode.Accepted and dialog.saved_id is not None
    row = person(bare_session, dialog.saved_id)
    assert row["display_name"] == "דנה כהן"  # whitespace collapsed by the service
    assert row["email"] == "Dana.Cohen@Lab.example"  # trimmed, case kept
    assert (row["phone"], row["department"], row["role_title"]) == ("050-1234567", "מחקר ופיתוח", "חוקרת בכירה")
    assert row["notes"] == "שורה ראשונה\nשורה שנייה"
    assert row["archived_at"] is None and row["notify_json"] == "{}"  # default preferences are not written


def test_editor_stores_changed_notification_preferences_exactly(bare_session, qtbot):
    dialog = PersonEditor(bare_session)
    qtbot.addWidget(dialog)
    defaults = people.default_notification_prefs()
    assert dialog.prefs() == defaults  # the boxes start at the service defaults
    dialog.channel_checks["email"].setChecked(True)
    dialog.channel_checks["in_app"].setChecked(False)
    dialog.event_checks["weekly_summary"].setChecked(True)
    dialog.event_checks["milestone"].setChecked(False)
    dialog.name_edit.setText("רונית")
    dialog.save_button.click()
    stored = people.notification_prefs(person(bare_session, dialog.saved_id))
    assert stored["channels"] == {"in_app": False, "windows": False, "email": True}
    assert stored["events"]["weekly_summary"] is True and stored["events"]["milestone"] is False
    assert stored == dialog.prefs()


def test_notification_section_is_collapsed_until_opened(bare_session, qtbot):
    dialog = PersonEditor(bare_session)
    qtbot.addWidget(dialog)
    dialog.show()
    section = dialog.notify_section
    assert not section.is_expanded() and not section.content.isVisible()
    qtbot.mouseClick(section.header, Qt.MouseButton.LeftButton)
    assert section.is_expanded() and section.content.isVisible()
    assert len(dialog.channel_checks) == 3 and len(dialog.event_checks) == 11
    assert all(box.isVisible() for box in (*dialog.channel_checks.values(), *dialog.event_checks.values()))
    qtbot.mouseClick(section.header, Qt.MouseButton.LeftButton)
    assert not section.content.isVisible()
    assert PersonEditor(bare_session, expand_notifications=True).notify_section.is_expanded()


def open_editor(session, qtbot, monkeypatch, screen_height: int) -> PersonEditor:
    """A shown editor with the notification section open, on a pretend screen of the given available height."""
    monkeypatch.setattr(PersonEditor, "_available_height", lambda self: screen_height)
    dialog = PersonEditor(session, expand_notifications=True)
    qtbot.addWidget(dialog)
    dialog.show()
    QApplication.processEvents()
    return dialog


def test_notification_panel_gets_its_full_height_on_a_tall_screen(bare_session, qtbot, monkeypatch):
    dialog = open_editor(bare_session, qtbot, monkeypatch, 2000)
    scroll = dialog.notify_scroll
    needed = dialog.notify_panel.minimumSizeHint()
    assert scroll.verticalScrollBar().maximum() == 0 and scroll.height() == needed.height()
    assert scroll.horizontalScrollBar().maximum() == 0  # the dialog widens instead of scrolling sideways
    viewport = scroll.viewport()
    boxes = (*dialog.channel_checks.values(), *dialog.event_checks.values())
    assert all(viewport.rect().contains(box.mapTo(viewport, box.rect().center())) for box in boxes)
    assert all(box.height() >= 28 for box in boxes)  # a comfortable hit target
    assert uicheck.clipped_widgets(dialog) == []


def test_notification_panel_scrolls_instead_of_pushing_the_buttons_off_a_short_screen(bare_session, qtbot, monkeypatch):
    probe = PersonEditor(bare_session)  # measures this machine's fonts: the collapsed dialog and the panel it opens
    qtbot.addWidget(probe)
    needed = probe.notify_panel.minimumSizeHint().height()
    screen = probe._collapsed_height + WINDOW_CHROME + (NOTIFY_MIN_HEIGHT + needed) // 2  # room for half of it
    dialog = open_editor(bare_session, qtbot, monkeypatch, screen)
    scroll = dialog.notify_scroll
    assert scroll.verticalScrollBar().maximum() > 0  # does not fit: it scrolls
    assert NOTIFY_MIN_HEIGHT <= scroll.height() < needed
    assert scroll.horizontalScrollBar().maximum() == 0
    assert dialog.height() <= screen - WINDOW_CHROME // 2  # the whole dialog, buttons included, fits on the screen
    assert dialog.buttons.geometry().bottom() <= dialog.height()
    scroll.verticalScrollBar().setValue(scroll.verticalScrollBar().maximum())  # the last event is reachable
    last = dialog.event_checks[people.NOTIFY_EVENTS[-1]]
    viewport = scroll.viewport()
    assert viewport.rect().contains(last.mapTo(viewport, last.rect().center()))
    assert uicheck.clipped_widgets(dialog) == []


def test_notification_panel_never_shrinks_below_a_usable_height(bare_session, qtbot, monkeypatch):
    dialog = open_editor(bare_session, qtbot, monkeypatch, 100)  # absurdly small screen: the dialog has to grow
    assert dialog.notify_scroll.height() >= NOTIFY_MIN_HEIGHT


def test_collapsing_and_reopening_the_notification_section_keeps_it_usable(bare_session, qtbot, monkeypatch):
    dialog = open_editor(bare_session, qtbot, monkeypatch, 2000)
    qtbot.mouseClick(dialog.notify_section.header, Qt.MouseButton.LeftButton)
    assert not dialog.notify_scroll.isVisible()
    qtbot.mouseClick(dialog.notify_section.header, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert dialog.notify_scroll.isVisible()
    assert dialog.notify_scroll.height() == dialog.notify_panel.minimumSizeHint().height()


def test_active_checkbox_is_a_comfortable_hit_target(bare_session, qtbot):
    dialog = PersonEditor(bare_session, add(bare_session, "דנה"))
    qtbot.addWidget(dialog)
    dialog.show()
    QApplication.processEvents()
    assert dialog.active_check.height() >= 28


def test_editor_shows_service_messages_inline_and_focuses_the_offender(bare_session, qtbot):
    dialog = PersonEditor(bare_session)
    qtbot.addWidget(dialog)
    dialog.show()
    cases = [
        ({"email": "not-an-email"}, t("error.invalid_email"), dialog.email_edit),
        ({"email": "a@b"}, t("error.invalid_email"), dialog.email_edit),
        ({"email": "a b@c.d"}, t("error.invalid_email"), dialog.email_edit),
        ({"phone": "1" * (people.PHONE_MAX + 1)}, t("error.too_long", limit=people.PHONE_MAX), dialog.phone_edit),
        ({"department": "מ" * (people.FIELD_MAX + 1)}, t("error.too_long", limit=people.FIELD_MAX), dialog.department_edit),
        ({"role": "ת" * (people.FIELD_MAX + 1)}, t("error.too_long", limit=people.FIELD_MAX), dialog.role_edit),
        ({"notes": "ה" * (people.NOTES_MAX + 1)}, t("error.too_long", limit=people.NOTES_MAX), dialog.notes_edit),
        ({"notes": "ה\x07"}, t("error.invalid_value"), dialog.notes_edit),
        ({"name": "ש" * (NAME_MAX + 1)}, t("error.too_long", limit=NAME_MAX), dialog.name_edit),
        ({"name": "ש\x07"}, t("error.invalid_value"), dialog.name_edit),
    ]
    for values, message, offender in cases:
        for edit in (dialog.name_edit, dialog.email_edit, dialog.phone_edit, dialog.department_edit, dialog.role_edit):
            edit.setText("")
        dialog.notes_edit.setPlainText("")
        dialog.name_edit.setText("דנה כהן")
        fill(dialog, **values)
        dialog.name_edit.setFocus()
        dialog.save_button.click()
        assert dialog.error_label.isVisible() and dialog.error_label.text() == message, values
        assert dialog.focusWidget() is offender, values
        assert dialog.saved_id is None
    assert people.list_people(bare_session.conn, include_archived=True) == []
    dialog.name_edit.setText("דנה כהן")  # typing clears the message
    assert not dialog.error_label.isVisible()


def test_editor_drops_invisible_characters_from_pasted_values(bare_session, qtbot):
    dialog = PersonEditor(bare_session)
    qtbot.addWidget(dialog)
    fill(dialog, name="‏דנה‎ כהן", email=f"{LRI}dana@lab.example⁩")  # as copied from an ltr() display
    dialog.save_button.click()
    row = person(bare_session, dialog.saved_id)
    assert row["display_name"] == "דנה כהן" and row["email"] == "dana@lab.example"


def test_duplicate_is_explained_in_terms_of_name_email_department_and_role(bare_session, qtbot):
    add(bare_session, "דנה כהן", email="dana@lab.example", department="מחקר", role_title="חוקרת")
    before = audit_count(bare_session)
    dialog = PersonEditor(bare_session)
    qtbot.addWidget(dialog)
    dialog.show()
    # the same person, spelled with niqqud, a final-letter variant, other case and a double space
    fill(dialog, name="דָּנָה  כהן", email="DANA@lab.example", department="מחקר", role="חוקרת")
    dialog.save_button.click()
    assert dialog.error_label.isVisible() and dialog.error_label.text() == t("error.person_duplicate")
    assert dialog.focusWidget() is dialog.name_edit and dialog.saved_id is None
    assert len(people.list_people(bare_session.conn)) == 1 and audit_count(bare_session) == before
    # a homonym is another person as soon as ONE of e-mail, department or role differs
    for field, value in (("email", "dana.k@lab.example"), ("department", "איכות"), ("role", "מנהלת")):
        homonym = PersonEditor(bare_session)
        qtbot.addWidget(homonym)
        fill(homonym, name="דנה כהן", email="dana@lab.example", department="מחקר", role="חוקרת")
        fill(homonym, **{field: value})
        homonym.save_button.click()
        assert homonym.saved_id is not None, field
        people.delete_person(bare_session, homonym.saved_id)


def test_localize_person_error_only_rewrites_the_duplicate_code():
    duplicate = ValidationError("duplicate_name", entity="person", name="x")
    assert localize_person_error(duplicate).code == "person_duplicate"
    other = ValidationError("invalid_email", field="email")
    assert localize_person_error(other) is other
    assert localize_person_error(ReadOnlyWorkspace()).code == "read_only"


def test_enter_saves_and_escape_cancels(bare_session, qtbot):
    dialog = PersonEditor(bare_session)
    qtbot.addWidget(dialog)
    dialog.show()
    dialog.name_edit.setText("נועה")
    dialog.name_edit.setFocus()
    qtbot.keyClick(dialog.name_edit, Qt.Key.Key_Return)
    qtbot.waitUntil(lambda: dialog.saved_id is not None, timeout=3000)
    assert person(bare_session, dialog.saved_id)["display_name"] == "נועה"
    clean = PersonEditor(bare_session)
    qtbot.addWidget(clean)
    clean.show()
    qtbot.keyClick(clean, Qt.Key.Key_Escape)  # nothing typed: closes without asking
    assert not clean.isVisible() and clean.saved_id is None


def test_cancelling_a_dirty_form_asks_first(bare_session, qtbot, script):
    dialog = PersonEditor(bare_session)
    qtbot.addWidget(dialog)
    dialog.show()
    dialog.name_edit.setText("נועה")
    script.confirms = [False, True]
    dialog.reject()
    assert dialog.isVisible()  # the user chose to keep editing
    assert script.confirm_calls[-1][1]["yes"] == t("form.discard") and script.confirm_calls[-1][1]["no"] == t("form.keep_editing")
    dialog.reject()
    assert not dialog.isVisible() and people.list_people(bare_session.conn) == []


# ------------------------------------------------------------------------------------------------ editor: edit


def test_editor_edit_prefills_and_changes_only_what_changed(bare_session, qtbot):
    pid = add(
        bare_session, "דנה כהן", email="dana@lab.example", phone="050-1", department="מחקר", role_title="חוקרת",
        notes="הערה", notify={"events": {"weekly_summary": True}},
    )
    dialog = PersonEditor(bare_session, pid)
    qtbot.addWidget(dialog)
    assert dialog.windowTitle() == t("people.editor.title_edit") and dialog.save_button.text() == t("common.save")
    assert dialog.fields() == {
        "display_name": "דנה כהן", "email": "dana@lab.example", "phone": "050-1", "department": "מחקר",
        "role_title": "חוקרת", "notes": "הערה",
    }
    assert dialog.event_checks["weekly_summary"].isChecked() and dialog.active_check.isChecked()
    assert not dialog.is_dirty()  # filling the form is not an edit
    ops_before = person_ops(bare_session, pid)
    dialog.department_edit.setText("איכות")
    dialog.save_button.click()
    row = person(bare_session, pid)
    assert (row["department"], row["display_name"], row["email"]) == ("איכות", "דנה כהן", "dana@lab.example")
    assert person_ops(bare_session, pid) == [*ops_before, "person_updated"]  # preferences untouched: no extra row
    assert dialog.saved_id == pid


def test_editor_clearing_optional_fields_stores_none(bare_session, qtbot):
    pid = add(bare_session, "דנה", email="d@lab.example", phone="1", department="מ", role_title="ת", notes="ה")
    dialog = PersonEditor(bare_session, pid)
    qtbot.addWidget(dialog)
    fill(dialog, email="", phone="", department="", role="", notes="")
    dialog.save_button.click()
    row = person(bare_session, pid)
    assert row["email"] is row["phone"] is row["department"] is row["role_title"] is row["notes"] is None


def test_editor_without_changes_closes_without_writing(bare_session, qtbot):
    pid = add(bare_session, "דנה כהן", email="dana@lab.example")
    before = audit_count(bare_session)
    dialog = PersonEditor(bare_session, pid)
    qtbot.addWidget(dialog)
    dialog.save_button.click()
    assert dialog.result() == dialog.DialogCode.Accepted and audit_count(bare_session) == before


def test_editor_preference_change_writes_one_notification_row(bare_session, qtbot):
    pid = add(bare_session, "דנה")
    dialog = PersonEditor(bare_session, pid)
    qtbot.addWidget(dialog)
    dialog.channel_checks["windows"].setChecked(True)
    dialog.save_button.click()
    assert person_ops(bare_session, pid).count("person_notifications_updated") == 1
    assert people.notification_prefs(person(bare_session, pid))["channels"]["windows"] is True


def test_editor_rename_to_a_duplicate_is_refused_inline(bare_session, qtbot):
    add(bare_session, "אבי לוי")
    pid = add(bare_session, "דנה כהן")
    dialog = PersonEditor(bare_session, pid)
    qtbot.addWidget(dialog)
    dialog.show()
    dialog.name_edit.setText("אבי לוי")
    dialog.save_button.click()
    assert dialog.error_label.text() == t("error.person_duplicate") and dialog.result() == 0
    assert person(bare_session, pid)["display_name"] == "דנה כהן"


def test_active_checkbox_archives_and_restores(bare_session, qtbot):
    pid = add(bare_session, "דנה כהן")
    dialog = PersonEditor(bare_session, pid)
    qtbot.addWidget(dialog)
    dialog.active_check.setChecked(False)
    dialog.save_button.click()
    assert person(bare_session, pid)["archived_at"] is not None
    again = PersonEditor(bare_session, pid)
    qtbot.addWidget(again)
    assert not again.active_check.isChecked()  # an inactive person opens unchecked
    fill(again, role="חוקרת")  # inactive people can be edited
    again.active_check.setChecked(True)
    again.save_button.click()
    row = person(bare_session, pid)
    assert row["archived_at"] is None and row["role_title"] == "חוקרת"
    ops = person_ops(bare_session, pid)
    assert "person_archived" in ops and "person_restored" in ops


def test_a_refused_restore_leaves_the_other_changes_unwritten(bare_session, qtbot):
    """Save = one transaction: the department change must not survive the duplicate refusal of the restore."""
    add(bare_session, "דנה כהן", department="מכירות")
    pid = add(bare_session, "דנה כהן", department="הנדסה")
    people.archive_person(bare_session, pid)
    dialog = PersonEditor(bare_session, pid)
    qtbot.addWidget(dialog)
    dialog.show()
    fill(dialog, department="מכירות")  # now identical to the live person ...
    dialog.active_check.setChecked(True)  # ... and restoring would make a duplicate
    dialog.save_button.click()
    assert dialog.error_label.text() == t("error.person_duplicate") and dialog.saved_id is None
    row = person(bare_session, pid)
    assert row["department"] == "הנדסה" and row["archived_at"] is not None


def test_a_failure_midway_rolls_back_the_whole_save(bare_session, qtbot, monkeypatch):
    pid = add(bare_session, "דנה כהן")

    def boom(*args, **kwargs):
        raise ValidationError("invalid_notify")

    monkeypatch.setattr(people, "set_notification_prefs", boom)
    dialog = PersonEditor(bare_session, pid)
    qtbot.addWidget(dialog)
    dialog.show()
    fill(dialog, name="שם חדש")
    dialog.event_checks["milestone"].setChecked(False)
    dialog.save_button.click()
    assert dialog.error_label.isVisible() and dialog.saved_id is None
    assert person(bare_session, pid)["display_name"] == "דנה כהן"
    assert not bare_session.conn.in_transaction


def test_editor_for_a_missing_person_is_refused(bare_session):
    with pytest.raises(ValidationError) as caught:
        PersonEditor(bare_session, 99999)
    assert caught.value.code == "entity_not_found"


# ------------------------------------------------------------------------------------------------ editor: read-only


def test_editor_in_a_read_only_session_shows_but_never_writes(ro_world, qtbot):
    session, active, _archived = ro_world
    before = audit_count(session)
    dialog = PersonEditor(session, active)
    qtbot.addWidget(dialog)
    dialog.show()
    assert dialog.windowTitle() == t("people.editor.title_view") and dialog.save_button is None
    assert dialog.read_only_label.isVisible()
    assert dialog.name_edit.text() == "דנה כהן" and dialog.email_edit.text() == "dana@lab.example"
    inputs = [dialog.name_edit, dialog.email_edit, dialog.phone_edit, dialog.department_edit, dialog.role_edit,
              dialog.notes_edit, dialog.active_check, *dialog.channel_checks.values(), *dialog.event_checks.values()]
    assert not any(widget.isEnabled() for widget in inputs)
    assert [b.text() for b in dialog.buttons.buttons()] == [t("common.close")]
    with pytest.raises(ReadOnlyWorkspace):
        dialog.perform_save()  # even a forced save is refused by the service
    dialog.accept()  # "Close"
    assert not dialog.isVisible() and audit_count(session) == before


# ------------------------------------------------------------------------------------------------ page: list


def test_empty_workspace_shows_the_empty_state_with_an_action(page, script):
    assert page.view.showing_placeholder() and not page.view.showing_no_results()
    assert page.view.empty.title_label.text() == t("people.empty.title")
    assert page.view.empty.action_button.text() == t("people.new")
    assert page.detail_scroll.isHidden() and page.count_label.isHidden()
    assert not page.edit_button.isEnabled() and not page.archive_button.isEnabled()
    assert page.new_button.isEnabled()
    assert page.selected_person_id() is None


def test_empty_state_action_creates_the_first_person_and_selects_them(page, script, bare_session):
    script.editor_action = accept_with(name="דנה כהן", email="dana@lab.example", department="מחקר")
    page.view.empty.action_button.click()
    people_now = people.list_people(bare_session.conn)
    assert [p["display_name"] for p in people_now] == ["דנה כהן"]
    new_id = people_now[0]["id"]
    assert not page.view.showing_placeholder() and page.selected_person_id() == new_id
    assert page.card.name_label.text() == "דנה כהן" and page.card.email_label.text() == "dana@lab.example"
    assert page.edit_button.isEnabled() and page.archive_button.isEnabled() and not page.detail_scroll.isHidden()
    assert script.editors[0].person_id is None


def test_list_shows_active_people_in_name_order_with_all_columns(page, bare_session):
    rid = add(bare_session, "רונית שָׁלוֹם", email="Ronit@Lab.example", department="רכש", role_title="מנהלת רכש")
    aid = add(bare_session, "אבי לוי", department="הנדסה")
    gone = add(bare_session, "משה פרידמן")
    people.archive_person(bare_session, gone)
    page.refresh()
    assert names(page) == ["אבי לוי", "רונית שָׁלוֹם"]  # service order; the archived person is not listed
    assert [c.key for c in page.view.table.columns][:5] == ["display_name", "department", "role_title", "email", "inactive"]
    assert cell(page, rid, "department") == "רכש" and cell(page, rid, "role_title") == "מנהלת רכש"
    assert cell(page, rid, "inactive") == t("people.status.active") and cell(page, aid, "email") == ""
    email = cell(page, rid, "email")
    assert email.startswith(LRI) and strip_isolates(email) == "Ronit@Lab.example"  # shown LTR, stored plain
    assert page.count_label.text() == t("widgets.shown_of_total", shown=2, total=2)


def test_inactive_people_are_listed_on_request_with_icon_text_and_dimming(page, bare_session):
    live = add(bare_session, "דנה כהן")
    gone = add(bare_session, "אבי לוי", email="avi@lab.example")
    people.archive_person(bare_session, gone)
    page.refresh()
    assert page.view.table.row_of(gone) is None
    page.show_inactive.setChecked(True)
    table = page.view.table
    assert names(page) == ["דנה כהן", "אבי לוי"]  # inactive people last
    assert cell(page, gone, "inactive") == t("people.status.inactive")
    status = table.item(table.row_of(gone), column(page, "inactive"))
    assert not status.icon().isNull() and status.foreground().color().name() == theme.current().muted.lower()
    live_status = table.item(table.row_of(live), column(page, "inactive"))
    assert not live_status.icon().isNull() and live_status.foreground().style() == Qt.BrushStyle.NoBrush
    assert table.item(table.row_of(gone), 0).foreground().color().name() == theme.current().muted.lower()
    assert page.count_label.text() == t("widgets.shown_of_total", shown=2, total=2)
    page.show_inactive.setChecked(False)
    assert names(page) == ["דנה כהן"]


def test_only_archived_people_show_the_empty_state_until_inactive_are_shown(page, bare_session):
    gone = add(bare_session, "אבי לוי")
    people.archive_person(bare_session, gone)
    page.refresh()
    assert page.view.showing_placeholder()
    assert "הצגת לא פעילים" in page.view.empty.hint_label.text()  # the hint says where they are
    page.show_inactive.setChecked(True)
    assert not page.view.showing_placeholder() and names(page) == ["אבי לוי"]


def test_sorting_by_header_keeps_selection_and_survives_refresh(page, bare_session):
    ids = {n: add(bare_session, n, department=d) for n, d in (("אבי", "ת"), ("דנה", "א"), ("רונית", "מ"))}
    page.refresh()
    assert page.select_person(ids["דנה"])
    table = page.view.table
    table.sortItems(0, Qt.SortOrder.DescendingOrder)
    assert names(page) == ["רונית", "דנה", "אבי"] and page.selected_person_id() == ids["דנה"]
    table.sortItems(column(page, "department"), Qt.SortOrder.AscendingOrder)
    assert names(page) == ["דנה", "רונית", "אבי"]
    page.refresh()
    assert names(page) == ["דנה", "רונית", "אבי"] and page.selected_person_id() == ids["דנה"]
    table.sortItems(column(page, "inactive"), Qt.SortOrder.AscendingOrder)  # sorting by the status column works
    assert page.selected_person_id() == ids["דנה"]


def test_selection_survives_refresh_and_follows_changes_made_elsewhere(page, bare_session):
    a = add(bare_session, "אבי")
    b = add(bare_session, "דנה", department="ישן")
    page.refresh()
    assert page.select_person(b)
    people.update_person(bare_session, b, {"display_name": "אלה", "department": "חדש"})  # not through the page
    add(bare_session, "בני")
    people.archive_person(bare_session, a)
    page.refresh()
    assert page.selected_person_id() == b
    assert page.card.name_label.text() == "אלה" and page.card.department_label.text() == "חדש"
    assert sorted(names(page)) == sorted(["אלה", "בני"])  # the archived person left the list


def test_selection_is_cleared_when_the_selected_person_disappears(page, bare_session):
    a = add(bare_session, "אבי")
    add(bare_session, "דנה")
    page.refresh()
    page.select_person(a)
    seen: list = []
    page.person_selected.connect(seen.append)
    people.delete_person(bare_session, a)  # removed behind the page's back
    page.refresh()
    assert page.selected_person_id() is None and seen[-1] is None
    assert not page.card.content.isVisible() and page.card.placeholder.isVisible()
    assert not page.edit_button.isEnabled() and not page.archive_button.isEnabled()


# ------------------------------------------------------------------------------------------------ page: search


@pytest.fixture
def searchable(page, bare_session):
    ids = {
        "ronit": add(bare_session, "רונית שָׁלוֹם", email="Ronit@Lab.example", department="רכש", role_title="מנהלת רכש"),
        "alon": add(bare_session, "אלון ברוך", department="הנדסה", role_title="מהנדס"),
        "yossi": add(bare_session, "יוסי בן־דוד", department="מעבדה"),
        "dr": add(bare_session, 'ד״ר נועה מלכין', role_title="רופאה"),
        "dana": add(bare_session, "דנה כהן", email="dana@lab.example", department="הנדסה"),
    }
    page.refresh()
    return page, ids


@pytest.mark.parametrize(
    ("query", "found"),
    [
        ("שלום", ["ronit"]),  # niqqud in the stored name
        ("שָׁלוֹם", ["ronit"]),  # niqqud in the query
        ("ברוכ", ["alon"]),  # final letter folded (ך == כ)
        ("מלכין", ["dr"]),  # final nun
        ("RONIT@LAB", ["ronit"]),  # e-mail, case-insensitive
        ("‎ronit‎", ["ronit"]),  # bidi marks pasted from an ltr() display
        ("הנדסה", ["alon", "dana"]),  # department
        ("מנהלת", ["ronit"]),  # role
        ("דנה הנדסה", ["dana"]),  # every word must match, across columns
        ("בן-דוד", ["yossi"]),  # a hyphen finds the stored maqaf
        ('ד"ר', ["dr"]),  # ASCII quote finds the stored gershayim
        ("   ", ["ronit", "alon", "yossi", "dr", "dana"]),
        ("פעיל", []),  # the status text is not searchable: it would match everybody
        ("לא קיים", []),
    ],
)
def test_search_uses_the_services_folding(searchable, query, found):
    page, ids = searchable
    search(page, query)
    assert sorted(page.view.table.ids()) == sorted(ids[k] for k in found)


def test_search_with_no_match_shows_the_no_results_state_and_its_button_clears_the_box(searchable):
    page, ids = searchable
    search(page, "לא קיים")
    assert page.view.showing_no_results() and page.count_label.text() == t("widgets.shown_of_total", shown=0, total=5)
    page.view.empty.action_button.click()
    assert page.search.text() == "" and not page.view.showing_placeholder() and page.view.table.visible_count() == 5


def test_a_selected_person_who_stops_matching_is_deselected(searchable):
    page, ids = searchable
    page.select_person(ids["alon"])
    search(page, "רונית")
    assert page.selected_person_id() is None and not page.edit_button.isEnabled()
    assert page.card.placeholder.isVisible()
    search(page, "")
    assert page.view.table.visible_count() == 5


def test_search_is_kept_across_refreshes_and_new_people(searchable, bare_session):
    page, ids = searchable
    search(page, "הנדסה")
    add(bare_session, "גיל", department="הנדסה")
    add(bare_session, "הדס", department="אחר")
    page.refresh()
    assert sorted(names(page)) == sorted(["אלון ברוך", "דנה כהן", "גיל"])
    assert page.count_label.text() == t("widgets.shown_of_total", shown=3, total=7)


def test_escape_clears_the_search_box(searchable, qtbot):
    page, ids = searchable
    search(page, "הנדסה")
    qtbot.keyClick(page.search, Qt.Key.Key_Escape)
    assert page.search.text() == "" and page.view.table.visible_count() == 5


def test_new_person_hidden_by_the_search_clears_it_and_is_selected(searchable, script, bare_session):
    page, ids = searchable
    search(page, "הנדסה")
    script.editor_action = accept_with(name="נעמי", department="כספים")
    page.new_person()
    new = [p["id"] for p in people.list_people(bare_session.conn) if p["display_name"] == "נעמי"][0]
    assert page.search.text() == "" and page.selected_person_id() == new


# ------------------------------------------------------------------------------------------------ page: detail card


def test_detail_card_shows_the_person_exactly_as_stored(page, bare_session):
    pid = add(
        bare_session, "דנה כהן", email="Dana@Lab.example", phone="050-1234567", department="מחקר ופיתוח",
        role_title="חוקרת בכירה", notes="שורה ראשונה\nשורה שנייה",
        notify={"channels": {"in_app": False, "email": True}, "events": {"weekly_summary": True, "milestone": False}},
    )
    page.refresh()
    page.select_person(pid)
    card = page.card
    row = person(bare_session, pid)
    assert card.name_label.text() == "דנה כהן" and card.status_label.text() == t("people.status.active")
    assert card.email_label.text() == "Dana@Lab.example" and card.phone_label.text() == "050-1234567"
    assert (card.department_label.text(), card.role_label.text()) == ("מחקר ופיתוח", "חוקרת בכירה")
    assert card.notes_label.text() == "שורה ראשונה\nשורה שנייה"
    assert card.created_label.text() == fmt_iso_datetime(row["created_at"])
    assert card.updated_label.text() == fmt_iso_datetime(row["updated_at"])
    channels, events = card.channels_label.text(), card.events_label.text()
    assert t("people.channel.email") in channels and t("people.channel.windows") not in channels
    assert t("people.channel.in_app") not in channels
    assert t("people.event.weekly_summary") in events and t("people.event.milestone") not in events
    assert t("people.event.deadline_missed") in events  # still on by default


def test_detail_card_marks_missing_values_and_inactive_people(page, bare_session):
    pid = add(bare_session, "אבי לוי")
    people.archive_person(bare_session, pid)
    page.show_inactive.setChecked(True)
    page.select_person(pid)
    card = page.card
    for label in (card.email_label, card.phone_label, card.department_label, card.role_label, card.notes_label):
        assert label.text() == t("people.detail.not_set") and label.objectName() == "muted"
    assert card.status_label.text() == t("people.status.inactive")
    people.update_person(bare_session, pid, {"role_title": "מהנדס"})
    page.refresh()
    assert card.role_label.text() == "מהנדס" and card.role_label.objectName() == ""


def test_detail_card_without_any_notification_enabled(bare_session, qtbot):
    pid = add(
        bare_session, "דנה",
        notify={"channels": dict.fromkeys(people.NOTIFY_CHANNELS, False), "events": dict.fromkeys(people.NOTIFY_EVENTS, False)},
    )
    card = PersonDetailCard()
    qtbot.addWidget(card)
    card.show_person(person(bare_session, pid))
    none = t("people.detail.none_enabled")
    assert card.channels_label.text() == t("people.detail.channels", value=none)
    assert card.events_label.text() == t("people.detail.events", value=none)


def test_user_text_is_never_interpreted_as_markup(page, bare_session):
    pid = add(bare_session, "<b>דנה</b> &amp; <i>כהן</i>", notes="<h1>הערה</h1>", department="<a href='x'>מחקר</a>")
    page.refresh()
    page.select_person(pid)
    card = page.card
    for label in (card.name_label, card.notes_label, card.department_label):
        assert label.textFormat() == Qt.TextFormat.PlainText
    assert card.name_label.text() == "<b>דנה</b> &amp; <i>כהן</i>" and card.notes_label.text() == "<h1>הערה</h1>"


def test_card_placeholder_when_nobody_is_selected(page, bare_session):
    add(bare_session, "אבי")
    page.refresh()
    page.view.table.clearSelection()
    assert page.card.placeholder.isVisible() and page.card.placeholder.text() == t("people.detail.select_hint")
    assert not page.card.content.isVisible()


def test_person_selected_fires_on_change_only_and_refreshed_after_every_reload(page, bare_session):
    a = add(bare_session, "אבי")
    b = add(bare_session, "דנה")
    page.refresh()
    selected: list = []
    reloads: list[int] = []
    page.person_selected.connect(selected.append)
    page.refreshed.connect(lambda: reloads.append(1))
    page.select_person(a)
    assert selected == [a]
    page.refresh()
    page.refresh()
    assert selected == [a] and len(reloads) == 2  # same selection: an extension re-reads, it is not re-targeted
    page.select_person(b)
    assert selected == [a, b]
    people.delete_person(bare_session, b)
    page.refresh()
    assert selected == [a, b, None] and len(reloads) == 3
    page.hide()
    page.show()  # shown again: reloaded again
    assert len(reloads) == 4 and selected == [a, b, None]


def test_every_mutation_through_the_page_announces_a_reload(page, script, bare_session):
    reloads: list[int] = []
    page.refreshed.connect(lambda: reloads.append(1))
    script.editor_action = accept_with(name="דנה כהן")
    page.new_person()
    assert len(reloads) >= 1
    before = len(reloads)
    script.confirms = [True]
    page.archive_selected()
    assert len(reloads) > before and page.view.table.total_count() == 0
    assert audit_count(bare_session) > 0


@pytest.mark.parametrize("size", [(740, 510), (1100, 700), (1366, 768)])
def test_long_values_stay_fully_readable_in_the_detail_card(make_page, bare_session, size):
    """Wrapped text makes the card's height depend on its width. Stock QScrollArea does not re-check that after the
    content changed, which used to squeeze a long note or e-mail into the old viewport height (cut off, no scroll)."""
    pid = add(
        bare_session, "פרופ׳ אברהם בן־שמעון־לוינשטיין הראשון והמכובד",
        email="abraham.ben-shimon.levinstein@department-of-experimental-physics.university.ac.il",
        department="המחלקה לפיזיקה ניסויית ויישומית של האוניברסיטה", role_title="חוקר בכיר ומרצה בכיר ומנהל מעבדה",
        notes="הערה ארוכה מאוד על האדם הזה. " * 14 + "\nשורה שנייה קצרה.",
    )
    page = make_page(bare_session)
    page.resize(*size)
    page.select_person(pid)
    for _ in range(3):
        QApplication.processEvents()
    card = page.card
    for label in (card.name_label, card.email_label, card.department_label, card.role_label, card.notes_label):
        assert label.height() >= label.heightForWidth(label.width()), label.text()[:20]
    assert uicheck.clipped_widgets(page) == []
    scroll = page.detail_scroll
    # everything is reachable: the scroll range covers whatever does not fit the viewport
    assert scroll.widget().height() >= scroll.widget().heightForWidth(scroll.widget().width())
    assert scroll.horizontalScrollBar().maximum() == 0
    bar = scroll.verticalScrollBar()
    bar.setValue(bar.maximum())
    QApplication.processEvents()
    bottom = card.updated_label.mapTo(scroll.viewport(), card.updated_label.rect().bottomLeft()).y()
    assert bottom <= scroll.viewport().height()  # scrolled to the end: the last line (dates) is visible


def test_card_scroll_range_follows_every_change_of_selection(make_page, bare_session):
    """Longer person: the card grows and scrolls at once; shorter person: the scroll range shrinks again at once
    (no event-loop turns in between - Qt used to resolve the layout one widget level per turn)."""
    short = add(bare_session, "אבי", department="הנדסה")
    long = add(bare_session, "דנה", notes="שורה ארוכה לבדיקה. " * 40)
    page = make_page(bare_session)
    page.resize(1100, 700)
    bar = page.detail_scroll.verticalScrollBar()
    page.select_person(short)
    base = bar.maximum()
    page.select_person(long)
    assert bar.maximum() > base + 200  # the long note makes the card scroll
    notes = page.card.notes_label
    assert notes.height() >= notes.heightForWidth(notes.width())
    page.select_person(short)
    assert bar.maximum() == base  # and shorter again
    page.view.table.clearSelection()  # the "select a person" hint is shorter still
    assert bar.maximum() == 0


def test_extension_area_sits_below_the_card_and_is_told_the_selection(page, bare_session):
    a = add(bare_session, "אבי")
    seen: list = []
    page.person_selected.connect(seen.append)
    holder = QLabel(t("common.loading"))  # what a later task would put there
    page.extension_layout.addWidget(holder)
    page.refresh()
    assert page.extension_area.objectName() == "person_extension_area" and page.extension_area.parent() is page.card.parent()
    page.select_person(a)
    assert seen[-1] == a and page.selected_person_id() == a
    QApplication.processEvents()
    assert page.extension_area.geometry().top() >= page.card.geometry().bottom()
    assert holder.isVisible()


# ------------------------------------------------------------------------------------------------ page: create / edit


def test_toolbar_new_edit_flow_through_the_page(page, script, bare_session):
    script.editor_action = accept_with(name="דנה כהן", email="dana@lab.example", phone="050-1", role="חוקרת")
    page.new_button.click()
    pid = page.selected_person_id()
    assert person(bare_session, pid)["role_title"] == "חוקרת" and cell(page, pid, "email") == f"{LRI}dana@lab.example⁩"
    script.editor_action = accept_with(role="חוקרת בכירה", department="מחקר")
    page.edit_button.click()
    assert script.editors[-1].person_id == pid and script.editors[-1].fields()["email"] == "dana@lab.example"
    assert cell(page, pid, "role_title") == "חוקרת בכירה" and cell(page, pid, "department") == "מחקר"
    assert page.selected_person_id() == pid and page.card.role_label.text() == "חוקרת בכירה"


def test_cancelled_editor_changes_nothing(page, script, bare_session):
    pid = add(bare_session, "דנה")
    page.refresh()
    page.select_person(pid)
    before = audit_count(bare_session)
    script.editor_action = cancel
    page.edit_button.click()
    page.new_button.click()
    assert audit_count(bare_session) == before and page.selected_person_id() == pid


def test_enter_and_double_click_open_the_editor_for_that_person(page, script, bare_session, qtbot):
    a = add(bare_session, "אבי")
    b = add(bare_session, "דנה")
    page.refresh()
    opened: list[int] = []
    script.editor_action = lambda dialog: (opened.append(dialog.person_id), cancel(dialog))
    page.select_person(b)
    table = page.view.table
    table.setFocus()
    qtbot.keyClick(table, Qt.Key.Key_Return)
    table.itemDoubleClicked.emit(table.item(table.row_of(a), 0))
    assert opened == [b, a]


def test_editor_for_a_person_deleted_meanwhile_reports_and_refreshes(page, script, bare_session):
    pid = add(bare_session, "אבי")
    add(bare_session, "דנה")
    page.refresh()
    page.select_person(pid)
    people.delete_person(bare_session, pid)
    page.edit_selected()
    assert script.errors == [t("error.entity_not_found")] and page.view.table.row_of(pid) is None
    assert script.editors == []


# ------------------------------------------------------------------------------------------------ page: archive / restore


def test_archive_asks_explains_and_keeps_references_and_history(page, script, bare_session):
    pid = add(bare_session, "דנה כהן")
    other = add(bare_session, "אבי לוי")
    attach_work(bare_session, pid)
    page.refresh()
    page.select_person(pid)
    script.confirms = [False, True]
    page.archive_button.click()  # "no": nothing changes
    text, kwargs = script.confirm_calls[0]
    assert "דנה כהן" in text and t("people.archive.refs", projects=1, tasks=1) in text
    assert "ההיסטוריה" in text and "לשחזר" in text and kwargs["yes"] == t("common.archive")
    assert person(bare_session, pid)["archived_at"] is None and page.selected_person_id() == pid
    page.archive_button.click()  # "yes"
    assert person(bare_session, pid)["archived_at"] is not None
    assert page.view.table.row_of(pid) is None and page.selected_person_id() is None
    assert page.view.table.row_of(other) is not None
    refs = people.person_references(bare_session.conn, pid)
    assert (refs.projects_led, refs.tasks_owned) == (1, 1)  # references survive
    assert person_ops(bare_session, pid) == ["person_created", "person_archived"]


def test_archive_without_references_does_not_mention_them(page, script, bare_session):
    pid = add(bare_session, "דנה כהן")
    page.refresh()
    page.select_person(pid)
    script.confirms = [False]
    page.archive_selected()
    assert t("people.archive.refs", projects=0, tasks=0) not in script.confirm_calls[0][0]
    assert "שיוכים קיימים" not in script.confirm_calls[0][0]


def test_inactive_person_stays_visible_dimmed_and_can_be_restored_without_asking(page, script, bare_session):
    pid = add(bare_session, "דנה כהן")
    page.show_inactive.setChecked(True)
    page.refresh()
    page.select_person(pid)
    script.confirms = [True]
    page.archive_button.click()
    assert cell(page, pid, "inactive") == t("people.status.inactive") and page.selected_person_id() == pid
    assert page.archive_button.text() == t("common.restore") and page.card.status_label.text() == t("people.status.inactive")
    script.confirm_calls.clear()
    page.archive_button.click()  # restore: no confirmation
    assert script.confirm_calls == [] and person(bare_session, pid)["archived_at"] is None
    assert page.archive_button.text() == t("common.archive") and cell(page, pid, "inactive") == t("people.status.active")


def test_restore_that_would_create_a_duplicate_is_explained_and_changes_nothing(page, script, bare_session):
    old = add(bare_session, "דנה כהן", department="מחקר")
    people.archive_person(bare_session, old)
    add(bare_session, "דנה כהן", department="מחקר")  # the same person entered again meanwhile
    page.show_inactive.setChecked(True)
    page.select_person(old)
    page.restore_selected()
    assert script.errors == [t("error.person_duplicate")]
    assert person(bare_session, old)["archived_at"] is not None and page.selected_person_id() == old


def test_a_service_refusal_while_archiving_is_shown_and_the_list_refreshed(page, script, bare_session, monkeypatch):
    pid = add(bare_session, "דנה")
    page.refresh()
    page.select_person(pid)

    def refuse(session, person_id):
        raise ValidationError("entity_not_found", entity="person", id=person_id)

    monkeypatch.setattr(people, "archive_person", refuse)
    script.confirms = [True]
    page.archive_selected()
    assert script.errors == [t("error.entity_not_found")] and page.selected_person_id() == pid


def test_delete_key_archives_after_confirmation_but_never_restores(page, script, bare_session, qtbot):
    pid = add(bare_session, "דנה כהן")
    add(bare_session, "אבי לוי")
    page.show_inactive.setChecked(True)
    page.refresh()
    page.select_person(pid)
    table = page.view.table
    table.setFocus()
    script.confirms = [False, True]
    qtbot.keyClick(table, Qt.Key.Key_Delete)
    assert person(bare_session, pid)["archived_at"] is None and len(script.confirm_calls) == 1
    qtbot.keyClick(table, Qt.Key.Key_Delete)
    assert person(bare_session, pid)["archived_at"] is not None and len(script.confirm_calls) == 2
    qtbot.keyClick(table, Qt.Key.Key_Delete)  # already inactive: Delete must not ask, restore or delete anything
    assert len(script.confirm_calls) == 2 and person(bare_session, pid)["archived_at"] is not None
    assert person(bare_session, pid) is not None


def test_delete_key_without_selection_does_nothing(page, script, bare_session, qtbot):
    add(bare_session, "דנה")
    page.refresh()
    page.view.table.clearSelection()
    page.view.table.setFocus()
    qtbot.keyClick(page.view.table, Qt.Key.Key_Delete)
    assert script.confirm_calls == []


# ------------------------------------------------------------------------------------------------ page: context menu


def labels_of(entries) -> list[str | None]:
    return [None if e is None else e[0] for e in entries]


def test_context_menu_entries_for_active_inactive_and_empty_area(page, bare_session):
    with_mail = add(bare_session, "דנה כהן", email="dana@lab.example")
    no_mail = add(bare_session, "אבי לוי")
    gone = add(bare_session, "משה", email="m@lab.example")
    people.archive_person(bare_session, gone)
    page.show_inactive.setChecked(True)
    entries = page.context_entries(with_mail)
    assert labels_of(entries) == [t("common.edit"), t("common.archive"), None, t("people.menu.copy_email")]
    assert [e[2] for e in entries if e] == [True, True, True]
    assert [e[2] for e in page.context_entries(no_mail) if e][-1] is False  # nothing to copy
    assert labels_of(page.context_entries(gone))[1] == t("common.restore")
    assert labels_of(page.context_entries(None)) == [t("people.new")]
    assert page.context_entries(424242) == []


def test_context_menu_actions_work_and_copy_the_plain_address(page, script, bare_session, monkeypatch):
    pid = add(bare_session, "דנה כהן", email="Dana@Lab.example")
    page.refresh()
    shown: list = []
    monkeypatch.setattr(people_page, "popup_menu", lambda parent, pos, entries: shown.append(entries))
    table = page.view.table
    rect = table.visualItemRect(table.item(table.row_of(pid), 0))
    table.customContextMenuRequested.emit(rect.center())
    assert page.selected_person_id() == pid and labels_of(shown[-1])[0] == t("common.edit")
    copy = [e for e in shown[-1] if e and e[0] == t("people.menu.copy_email")][0]
    copy[1]()
    clipboard = QGuiApplication.clipboard().text()
    assert clipboard == "Dana@Lab.example" and LRI not in clipboard and "⁩" not in clipboard
    script.confirms = [True]
    [e for e in shown[-1] if e and e[0] == t("common.archive")][0][1]()
    assert person(bare_session, pid)["archived_at"] is not None
    table.customContextMenuRequested.emit(QPoint(2, table.viewport().height() - 2))  # empty area
    assert labels_of(shown[-1]) == [t("people.new")]


def test_copy_email_without_an_address_or_person_is_a_no_op(page, bare_session):
    pid = add(bare_session, "אבי")
    QGuiApplication.clipboard().setText("קודם")
    assert page.copy_email(pid) is False and page.copy_email(99999) is False
    assert QGuiApplication.clipboard().text() == "קודם"


# ------------------------------------------------------------------------------------------------ page: read-only


def test_read_only_page_views_but_every_mutating_control_is_disabled(ro_world, make_page, script, qtbot):
    session, active, archived = ro_world
    page = make_page(session)
    page.show_inactive.setChecked(True)
    page.select_person(active)
    before = audit_count(session)
    for button in (page.new_button, page.edit_button, page.archive_button):
        assert not button.isEnabled() and button.toolTip() == t("widgets.read_only_tooltip")
    assert page.search.isEnabled() and page.show_inactive.isEnabled()  # viewing is allowed
    assert page.card.name_label.text() == "דנה כהן" and page.card.department_label.text() == "מחקר"
    page.select_person(archived)
    assert not page.archive_button.isEnabled() and page.archive_button.text() == t("common.restore")
    # entry points that bypass the buttons do nothing
    page.new_person()
    page.edit_selected()
    page.archive_selected()
    page.restore_selected()
    page.view.table.setFocus()
    qtbot.keyClick(page.view.table, Qt.Key.Key_Delete)
    assert script.confirm_calls == [] and script.editors == [] and script.errors == []
    assert audit_count(session) == before


def test_read_only_context_menu_offers_viewing_and_copying_only(ro_world, make_page):
    session, active, archived = ro_world
    page = make_page(session)
    page.show_inactive.setChecked(True)
    entries = page.context_entries(active)
    assert labels_of(entries) == [t("people.view"), t("common.archive"), None, t("people.menu.copy_email")]
    assert [e[2] for e in entries if e] == [True, False, True]
    assert [e[2] for e in page.context_entries(None) if e] == [False]
    assert labels_of(page.context_entries(archived))[1] == t("common.restore")
    assert [e[2] for e in page.context_entries(archived) if e][1] is False


def test_read_only_enter_opens_the_same_dialog_as_a_viewer(ro_world, make_page, script, qtbot):
    session, active, _archived = ro_world
    page = make_page(session)
    page.select_person(active)
    seen: list = []

    def inspect(dialog: PersonEditor) -> None:
        seen.append((dialog.read_only, dialog.save_button, dialog.name_edit.isEnabled(), dialog.name_edit.text()))
        dialog.accept()

    script.editor_action = inspect
    page.view.table.setFocus()
    qtbot.keyClick(page.view.table, Qt.Key.Key_Return)
    assert seen == [(True, None, False, "דנה כהן")]


@pytest.fixture
def ro_empty_session(new_workspace):
    session = ws.open_workspace(new_workspace(), read_only=True, actor="בודק")
    yield session
    session.close()


def test_read_only_empty_state_action_is_disabled(ro_empty_session, make_page):
    page = make_page(ro_empty_session)
    assert page.view.showing_placeholder() and not page.view.empty.action_button.isEnabled()
    assert not page.new_button.isEnabled()


def test_read_only_no_match_state_still_lets_the_user_clear_the_search(ro_world, make_page):
    """Clearing a search is viewing, not a mutation: only the "create the first person" button is disabled."""
    session, _active, _archived = ro_world
    page = make_page(session)
    search(page, "לא קיים")
    assert page.view.showing_no_results()
    button = page.view.empty.action_button
    assert button.isEnabled() and button.text() == t("widgets.clear_search")
    button.click()
    assert page.search.text() == "" and not page.view.showing_placeholder() and page.view.table.visible_count() == 1
    assert not page.new_button.isEnabled()  # still read-only


def test_read_only_services_still_refuse(ro_world):
    session, active, _archived = ro_world
    with pytest.raises(ReadOnlyWorkspace):
        people.archive_person(session, active)
    with pytest.raises(ReadOnlyWorkspace):
        people.create_person(session, "מישהו")


# ------------------------------------------------------------------------------------------------ page: lifecycle


def test_page_refreshes_itself_when_shown_again(page, bare_session):
    add(bare_session, "אבי")
    page.refresh()
    page.hide()
    add(bare_session, "דנה")  # changed while the page was not visible
    assert page.view.table.total_count() == 1
    page.show()
    assert page.view.table.total_count() == 2


def test_page_refreshes_when_its_window_is_activated_again(page, bare_session):
    add(bare_session, "אבי")
    add(bare_session, "דנה")
    QApplication.sendEvent(page, QEvent(QEvent.Type.WindowActivate))  # back from another window or a dialog
    assert page.view.table.total_count() == 2


def test_theme_change_repaints_without_losing_the_selection(page, bare_session, controller):
    pid = add(bare_session, "דנה")
    page.refresh()
    page.select_person(pid)
    controller.theme_changed.emit()
    assert page.selected_person_id() == pid


def test_narrow_tables_drop_the_less_important_columns(page, bare_session):
    add(bare_session, "דנה", email="d@lab.example", department="מחקר", role_title="חוקרת")
    page.refresh()
    page.resize(1400, 700)
    QApplication.processEvents()
    assert page.visible_column_keys() == ["display_name", "department", "role_title", "email", "inactive"]
    page.resize(740, 510)
    QApplication.processEvents()
    keys = page.visible_column_keys()
    assert "display_name" in keys and "inactive" in keys and "role_title" not in keys and "email" not in keys
    page.resize(1400, 700)
    QApplication.processEvents()
    assert len(page.visible_column_keys()) == 5
    assert page.view.table.isColumnHidden(column(page, "search"))  # the folded search text never shows


def test_page_text_is_hebrew_and_widgets_have_accessible_names(page):
    assert page.heading.text() == t("nav.people") and page.subtitle.text() == t("people.subtitle")
    assert page.view.table.accessibleName() == t("people.table_accessible")
    assert page.search.placeholderText() == t("people.search_placeholder") and page.search.accessibleName()
    assert all(
        b.height() >= 28 for b in (page.new_button, page.edit_button, page.archive_button, page.search, page.show_inactive)
    )
