"""Adversarial review, lens 1 (behaviour and robustness) of the People page and the person editor.

The page is driven like a hostile, hurried user: stale selections after the data changed behind its back, hostile
names (markup, direction marks, unbreakable 120-character words), 500 rows, key spam, read-only sessions and
service refusals. Nothing may open a real modal loop: every ``exec`` is replaced, a timer closes any modal that
still shows up (so a bug cannot hang the run) and the autouse fixture fails the test that produced it.
"""

from __future__ import annotations

import gc
import hashlib
import os
import shutil
import time
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QEvent, QPoint, Qt, QTimer
from PySide6.QtGui import QTextDocument
from PySide6.QtGui import Qt as GuiQt
from PySide6.QtWidgets import QApplication, QDialog, QMenu, QMessageBox

import researchmanager.ui.pages.people as people_page
from researchmanager.core import people
from researchmanager.core import workspace as ws
from researchmanager.core.classification import NAME_MAX
from researchmanager.errors import RMError
from researchmanager.i18n import t
from researchmanager.ui import dialogs
from researchmanager.ui.editors.person_editor import PersonEditor
from researchmanager.ui.pages.people import PeoplePage

REAL_CONFIRM = dialogs.confirm  # the unpatched function (the autouse fixture replaces it on the module)
LRM, RLM, RLO, PDF_, LRI, PDI = "‎", "‏", "‮", "‬", "⁦", "⁩"


# ------------------------------------------------------------------------------------------------ harness


@pytest.fixture(autouse=True)
def ui(monkeypatch, qtbot, rtl_app):
    """Recorders instead of modal boxes; any unscripted modal is closed by a timer and fails the test."""
    rec = SimpleNamespace(
        confirms=[], confirm_texts=[], errors=[], answer=False, stray=[], menus=[], editors=[], editor_action=None
    )

    def confirm(parent, text, **kwargs):
        rec.confirm_texts.append(text)
        rec.confirms.append(kwargs)
        return rec.answer

    def show_error(parent, error, **kwargs):
        rec.errors.append(error)

    def forbidden(*args, **kwargs):
        raise AssertionError("unexpected modal box")

    def stray_exec(self, *args, **kwargs):
        rec.stray.append(type(self).__name__)
        raise AssertionError(f"unscripted modal {type(self).__name__}.exec()")

    def editor_exec(dialog):
        rec.editors.append(dialog)
        if rec.editor_action is None:
            raise AssertionError("the editor was opened but no action was scripted")
        rec.editor_action(dialog)
        return int(dialog.result())

    monkeypatch.setattr(dialogs, "confirm", confirm)
    monkeypatch.setattr(dialogs, "show_error", show_error)
    for name in ("info", "warn", "choose"):
        monkeypatch.setattr(dialogs, name, forbidden)
    for cls in (QDialog, QMenu, QMessageBox):
        monkeypatch.setattr(cls, "exec", stray_exec)
    monkeypatch.setattr(PersonEditor, "exec", editor_exec)
    monkeypatch.setattr(people_page, "popup_menu", lambda parent, pos, entries: rec.menus.append(list(entries)))

    watchdog = QTimer()
    watchdog.setInterval(200)

    def close_modal():
        widget = QApplication.activeModalWidget() or QApplication.activePopupWidget()
        if widget is not None:
            rec.stray.append(type(widget).__name__)
            widget.close()

    watchdog.timeout.connect(close_modal)
    watchdog.start()
    yield rec
    watchdog.stop()
    for _ in range(2):
        gc.collect()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert rec.stray == [], f"a real modal box appeared: {rec.stray}"


@pytest.fixture(scope="module")
def template_workspace(tmp_path_factory):
    path = tmp_path_factory.mktemp("people-adv1") / "template.rmdb"
    ws.create_workspace(path, "מחלקת מחקר", actor="tester", seed=None)
    return path


@pytest.fixture
def new_workspace(template_workspace, tmp_path):
    counter = {"n": 0}

    def make():
        counter["n"] += 1
        target = tmp_path / f"adv{counter['n']}.rmdb"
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
    def make(session, size=(1100, 700)) -> PeoplePage:
        page = PeoplePage(controller, session)
        qtbot.addWidget(page)
        page.resize(*size)
        page.show()
        QApplication.processEvents()
        return page

    return make


@pytest.fixture
def page(make_page, bare_session) -> PeoplePage:
    return make_page(bare_session)


def add(session, name: str, **fields) -> int:
    return people.create_person(session, name, **fields)


def row_of(session, person_id: int):
    return people.get_person(session.conn, person_id)


def ids_in_table(page: PeoplePage) -> list[int]:
    return page.view.table.ids()


def audit_count(session) -> int:
    return session.conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0]


def shown_as_rendered(text: str) -> str:
    """What Qt displays for *text* in a label/tooltip/message box with automatic text format."""
    if GuiQt.mightBeRichText(text):
        doc = QTextDocument()
        doc.setHtml(text)
        return doc.toPlainText()
    return text


# ------------------------------------------------------------------------------------------------ stale selection


def test_archive_of_a_person_deleted_behind_the_page_refreshes_the_list(page, bare_session):
    """The selected person was deleted by someone else: Archive must not just do nothing and leave a ghost row."""
    ghost = add(bare_session, "אבי")
    add(bare_session, "דנה")
    page.refresh()
    page.select_person(ghost)
    people.delete_person(bare_session, ghost)  # behind the page's back
    page.archive_selected()
    assert page.view.table.row_of(ghost) is None, "the deleted person is still listed after pressing Archive"


def test_archive_button_never_restores_a_person_archived_elsewhere(page, bare_session, ui):
    """The button says "archive"; the person was already archived by someone else. Pressing it must never turn
    into a silent *restore* (the opposite of what the button promised, and without any confirmation)."""
    pid = add(bare_session, "דנה כהן")
    page.refresh()
    page.select_person(pid)
    assert page.archive_button.text() == t("common.archive")
    people.archive_person(bare_session, pid)  # behind the page's back
    ui.answer = True
    page.archive_button.click()
    assert row_of(bare_session, pid)["archived_at"] is not None, "the Archive button restored the person"


def test_restore_of_a_person_deleted_behind_the_page_refreshes_the_list(page, bare_session):
    gone = add(bare_session, "אבי")
    people.archive_person(bare_session, gone)
    add(bare_session, "דנה")
    page.show_inactive.setChecked(True)
    page.select_person(gone)
    assert page.archive_button.text() == t("common.restore")
    people.delete_person(bare_session, gone)
    page.restore_selected()
    assert page.view.table.row_of(gone) is None


# ------------------------------------------------------------------------------------------------ hostile text


HOSTILE = [
    "<b>דנה</b> כהן",
    "<h1>גדול</h1>",
    "<a href='https://example.invalid/x'>לחצו כאן</a>",
    "<img src='file:///C:/Windows/win.ini'> תמונה",
    "&lt;i&gt; ישות &amp;",
]


@pytest.mark.parametrize("name", HOSTILE)
def test_archive_confirmation_shows_the_name_literally(page, bare_session, monkeypatch, name):
    """The confirmation is a real QMessageBox with automatic text format: a name that looks like HTML is rendered
    (tags swallowed, links clickable) instead of shown as typed - the user confirms against the wrong text."""
    pid = add(bare_session, name)
    page.refresh()
    page.select_person(pid)
    seen: list[tuple[str, object]] = []

    def capture(self):
        seen.append((self.text(), self.textFormat()))
        return 0

    monkeypatch.setattr(dialogs, "confirm", REAL_CONFIRM)
    monkeypatch.setattr(QMessageBox, "exec", capture)
    page.archive_selected()
    assert len(seen) == 1
    text, fmt = seen[0]
    if fmt == Qt.TextFormat.PlainText:
        rendered = text
    elif fmt == Qt.TextFormat.RichText:
        rendered = shown_as_rendered("<html>" + text)
    else:
        rendered = shown_as_rendered(text)
    assert name in rendered, f"the confirmation displays {rendered[:80]!r} instead of the name {name!r}"
    assert row_of(bare_session, pid)["archived_at"] is None


@pytest.mark.parametrize("name", HOSTILE[:3])
def test_cell_tooltips_show_the_values_literally(page, bare_session, name):
    """Cell tooltips carry the full raw value; Qt renders a tooltip that looks like HTML as HTML."""
    pid = add(bare_session, name, department=name, role_title=name)
    page.refresh()
    table = page.view.table
    for key in ("display_name", "department", "role_title"):
        col = [c.key for c in table.columns].index(key)
        tip = table.item(table.row_of(pid), col).toolTip()
        assert name in shown_as_rendered(tip), f"{key}: the tooltip displays {shown_as_rendered(tip)!r}"


def test_hostile_names_survive_the_editor_and_never_store_direction_marks(page, bare_session, ui):
    raw = f"{RLO}דנה{PDF_} {LRM}כהן{RLM} {LRI}Dana{PDI}"
    ui.editor_action = lambda d: (d.name_edit.setText(raw), d.save_button.click())
    page.new_person()
    pid = page.selected_person_id()
    stored = row_of(bare_session, pid)["display_name"]
    assert stored == "דנה כהן Dana"
    assert not any(ch in stored for ch in (LRM, RLM, RLO, PDF_, LRI, PDI))
    assert page.card.name_label.text() == stored
    table = page.view.table
    assert table.item(table.row_of(pid), 0).text() == stored


def test_name_of_exactly_the_limit_is_accepted_and_one_more_is_refused_inline(page, bare_session, ui):
    exact = "ש" * NAME_MAX
    ui.editor_action = lambda d: (d.name_edit.setText(exact), d.save_button.click())
    page.new_person()
    pid = page.selected_person_id()
    assert row_of(bare_session, pid)["display_name"] == exact
    assert page.card.name_label.text() == exact
    messages: list[str] = []

    def too_long(d):
        d.name_edit.setText(exact + "ש")
        d.save_button.click()
        messages.append(d.error_label.text())
        d.reject()

    ui.editor_action = too_long
    ui.answer = True  # confirm discarding the dirty form
    page.new_person()
    assert messages == [t("error.too_long", limit=NAME_MAX)]
    assert len(people.list_people(bare_session.conn)) == 1


@pytest.mark.parametrize("size", [(740, 510), (1100, 700), (1366, 768)])
def test_unbreakable_long_values_stay_reachable_in_the_card(make_page, bare_session, size):
    """A 120-letter name, a 64+190-character e-mail and 120-letter department/role without a single space cannot
    wrap: nothing may be cut off silently (the card must scroll to them) and the table must keep its width."""
    name = "ש" * NAME_MAX
    email = "a" * 64 + "@" + "b" * 100 + "." + "c" * 80 + ".com"
    pid = add(
        bare_session, name, email=email, department="מ" * 120, role_title="ת" * 120, notes="ה" * 1500,
    )
    page = make_page(bare_session, size)
    page.select_person(pid)
    for _ in range(3):
        QApplication.processEvents()
    scroll = page.detail_scroll
    card = page.card
    hbar = scroll.horizontalScrollBar()
    viewport = scroll.viewport()
    for label in (card.name_label, card.email_label, card.department_label, card.role_label, card.notes_label):
        need = label.fontMetrics().horizontalAdvance(label.text())
        visible_width = label.width()
        fully_inside = visible_width >= need  # the whole single line fits ...
        wrapped = label.height() > label.fontMetrics().lineSpacing() * 1.5  # ... or it wrapped (anywhere)
        reachable = hbar.maximum() > 0 or fully_inside or wrapped
        assert reachable, f"{label.text()[:12]}... is cut off with nothing to scroll to"
    # the page must stay usable: the table keeps at least its minimum width
    assert page.view.width() >= people_page.MASTER_MIN_WIDTH - 1
    assert viewport.width() >= people_page.DETAIL_MIN_WIDTH - 20


# ------------------------------------------------------------------------------------------------ 500 rows


def populate(session, count: int) -> list[int]:
    ids = []
    for n in range(count):
        ids.append(add(session, f"אדם {n:04d}", email=f"p{n}@lab.example", department=f"מחלקה {n % 17}",
                       role_title=f"תפקיד {n % 9}"))
    return ids


def test_500_people_refresh_search_sort_and_keys_stay_responsive(page, bare_session, qtbot):
    ids = populate(bare_session, 500)
    t0 = time.perf_counter()
    page.refresh()
    refresh_s = time.perf_counter() - t0
    assert page.view.table.total_count() == 500 and page.count_label.text() == t("widgets.shown_of_total", shown=500, total=500)
    assert refresh_s < 3.0, f"refresh of 500 people took {refresh_s:.2f}s"
    # search, with the debounce flushed
    t0 = time.perf_counter()
    page.search.setText("מחלקה 3")
    page.search.flush()
    assert time.perf_counter() - t0 < 2.0
    assert set(page.view.table.ids()) == {r["id"] for r in people.list_people(bare_session.conn, query="מחלקה 3")}
    page.search.setText("")
    assert page.view.table.visible_count() == 500
    # every header sorted once
    t0 = time.perf_counter()
    for col in range(5):
        for order in (Qt.SortOrder.DescendingOrder, Qt.SortOrder.AscendingOrder):
            page.view.table.sortItems(col, order)
    assert time.perf_counter() - t0 < 5.0
    # arrow-key walk through 60 rows
    page.select_person(ids[0])
    page.view.table.setFocus()
    t0 = time.perf_counter()
    for _ in range(60):
        qtbot.keyClick(page.view.table, Qt.Key.Key_Down)
    assert time.perf_counter() - t0 < 5.0
    assert page.selected_person_id() is not None
    assert page.card.name_label.text() == row_of(bare_session, page.selected_person_id())["display_name"]


def test_window_reactivation_does_not_yank_the_scrolled_table_back_to_the_selection(page, bare_session):
    """Alt-tabbing back reloads the list. A user who scrolled away from the selected row must stay where they are."""
    ids = populate(bare_session, 300)
    page.refresh()
    table = page.view.table
    page.select_person(ids[250])
    QApplication.processEvents()
    bar = table.verticalScrollBar()
    bar.setValue(0)
    QApplication.processEvents()
    assert bar.value() == 0
    QApplication.sendEvent(page, QEvent(QEvent.Type.WindowActivate))
    QApplication.processEvents()
    assert page.selected_person_id() == ids[250]
    assert bar.value() == 0, f"the table jumped to row {bar.value()} on window activation"


def test_reload_keeps_the_scroll_position_of_a_long_detail_card(page, bare_session):
    pid = add(bare_session, "דנה כהן", notes=("שורה ארוכה לבדיקה של גלילה. " * 60))
    page.refresh()
    page.select_person(pid)
    for _ in range(3):
        QApplication.processEvents()
    bar = page.detail_scroll.verticalScrollBar()
    assert bar.maximum() > 100
    bar.setValue(bar.maximum() // 2)
    wanted = bar.value()
    page.refresh()
    QApplication.sendEvent(page, QEvent(QEvent.Type.WindowActivate))
    QApplication.processEvents()
    assert bar.value() == wanted, f"the card was scrolled back from {wanted} to {bar.value()} by a reload"


# ------------------------------------------------------------------------------------------------ key spam


def test_delete_key_spam_asks_once_and_archives_once(page, bare_session, ui, qtbot):
    pid = add(bare_session, "דנה כהן")
    add(bare_session, "אבי לוי")
    page.refresh()
    page.select_person(pid)
    ui.answer = True
    table = page.view.table
    table.setFocus()
    for _ in range(20):
        qtbot.keyClick(table, Qt.Key.Key_Delete)
    assert len(ui.confirm_texts) == 1
    assert row_of(bare_session, pid)["archived_at"] is not None
    ops = bare_session.conn.execute(
        "SELECT COUNT(*) FROM audit_log WHERE entity_kind='person' AND entity_id=? AND operation='person_archived'",
        (pid,),
    ).fetchone()[0]
    assert ops == 1


def test_enter_spam_opens_one_editor_per_press_and_nothing_is_written(page, bare_session, ui, qtbot):
    pid = add(bare_session, "דנה כהן")
    page.refresh()
    page.select_person(pid)
    ui.editor_action = lambda d: d.reject()
    table = page.view.table
    table.setFocus()
    before = audit_count(bare_session)
    for _ in range(10):
        qtbot.keyClick(table, Qt.Key.Key_Return)
        qtbot.keyClick(table, Qt.Key.Key_Enter)
    assert len(ui.editors) == 20 and all(d.person_id == pid for d in ui.editors)
    assert audit_count(bare_session) == before and page.selected_person_id() == pid


def test_the_archive_confirmation_defaults_to_no_and_names_the_person(page, bare_session, ui):
    pid = add(bare_session, "דנה כהן")
    page.refresh()
    page.select_person(pid)
    page.archive_selected()
    assert len(ui.confirms) == 1 and not ui.confirms[0].get("default_yes", False)
    assert "דנה כהן" in ui.confirm_texts[0] and row_of(bare_session, pid)["archived_at"] is None


def test_delete_key_in_the_search_box_does_not_archive(page, bare_session, ui, qtbot):
    pid = add(bare_session, "דנה כהן")
    page.refresh()
    page.select_person(pid)
    ui.answer = True
    page.search.setFocus()
    page.search.setText("דנה")
    qtbot.keyClick(page.search, Qt.Key.Key_Delete)
    assert ui.confirm_texts == [] and row_of(bare_session, pid)["archived_at"] is None


def test_escape_with_an_empty_search_box_does_not_disturb_the_page(page, bare_session, qtbot):
    pid = add(bare_session, "דנה")
    page.refresh()
    page.select_person(pid)
    qtbot.keyClick(page.search, Qt.Key.Key_Escape)
    assert page.selected_person_id() == pid and page.search.text() == ""


# ------------------------------------------------------------------------------------------------ editor


def test_editor_hammered_with_refusals_changes_nothing_and_recovers(bare_session, qtbot):
    dialog = PersonEditor(bare_session)
    qtbot.addWidget(dialog)
    dialog.show()
    before = audit_count(bare_session)
    dialog.name_edit.setText("דנה כהן")
    dialog.email_edit.setText("not-an-email")
    for _ in range(50):
        dialog.save_button.click()
        assert dialog.error_label.text() == t("error.invalid_email")
        assert dialog.saved_id is None and dialog.result() == 0
    assert people.list_people(bare_session.conn, include_archived=True) == [] and audit_count(bare_session) == before
    assert not bare_session.conn.in_transaction
    dialog.email_edit.setText("dana@lab.example")  # typing clears the message
    assert not dialog.error_label.isVisible()
    dialog.save_button.click()
    assert dialog.saved_id is not None and dialog.result() == dialog.DialogCode.Accepted
    assert len(people.list_people(bare_session.conn)) == 1


def test_editor_save_after_the_person_was_deleted_meanwhile_shows_the_service_message(bare_session, qtbot):
    pid = add(bare_session, "דנה כהן")
    dialog = PersonEditor(bare_session, pid)
    qtbot.addWidget(dialog)
    dialog.show()
    people.delete_person(bare_session, pid)
    dialog.role_edit.setText("חוקרת")
    dialog.save_button.click()
    assert dialog.error_label.isVisible() and dialog.error_label.text() == t("error.entity_not_found")
    assert dialog.saved_id is None and not bare_session.conn.in_transaction
    assert people.list_people(bare_session.conn, include_archived=True) == []


def test_editor_save_after_a_homonym_appeared_meanwhile_is_refused_inline(bare_session, qtbot):
    first = add(bare_session, "דנה כהן", department="מחקר")
    dialog = PersonEditor(bare_session, first)
    qtbot.addWidget(dialog)
    dialog.show()
    add(bare_session, "דנה כהן", department="איכות")  # entered elsewhere meanwhile
    dialog.department_edit.setText("איכות")
    dialog.save_button.click()
    assert dialog.error_label.text() == t("error.person_duplicate")
    assert row_of(bare_session, first)["department"] == "מחקר"


def test_editor_keeps_notes_newlines_and_does_not_double_save_on_enter_in_a_line_edit(bare_session, qtbot):
    dialog = PersonEditor(bare_session)
    qtbot.addWidget(dialog)
    dialog.show()
    dialog.name_edit.setText("נועה")
    dialog.notes_edit.setPlainText("א\n\nב")
    dialog.role_edit.setFocus()
    qtbot.keyClick(dialog.role_edit, Qt.Key.Key_Return)
    qtbot.waitUntil(lambda: dialog.saved_id is not None, timeout=3000)
    assert row_of(bare_session, dialog.saved_id)["notes"] == "א\n\nב"
    assert len(people.list_people(bare_session.conn)) == 1


def test_corrupt_notification_json_is_shown_as_defaults_and_does_not_break_the_editor(page, bare_session, qtbot):
    pid = add(bare_session, "דנה")
    bare_session.conn.execute(
        "UPDATE person SET notify_json = ? WHERE id = ?",
        ('{"channels": {"email": "yes", "bogus": true, "in_app": false}, "events": [], "extra": 1}', pid),
    )
    page.refresh()
    page.select_person(pid)
    assert page.card.channels_label.isVisible()
    dialog = PersonEditor(bare_session, pid)
    qtbot.addWidget(dialog)
    prefs = dialog.prefs()
    assert prefs["channels"] == {"in_app": False, "windows": False, "email": False}
    assert prefs["events"] == people.default_notification_prefs()["events"]
    dialog.show()
    dialog.save_button.click()  # unchanged: must not rewrite or raise
    assert dialog.saved_id == pid


# ------------------------------------------------------------------------------------------------ read-only


def snapshot_dir(path) -> dict[str, tuple[int, str]]:
    out = {}
    for entry in sorted(os.listdir(path.parent)):
        full = path.parent / entry
        if full.is_file():
            out[entry] = (full.stat().st_size, hashlib.sha256(full.read_bytes()).hexdigest())
    return out


def test_read_only_page_never_writes_a_byte_through_any_entry_point(new_workspace, make_page, ui, qtbot):
    path = new_workspace()
    writer = ws.open_workspace(path, read_only=False, actor="בודק")
    live = add(writer, "דנה כהן", email="dana@lab.example", department="מחקר")
    gone = add(writer, "אבי לוי")
    people.archive_person(writer, gone)
    writer.close()
    before = snapshot_dir(path)
    session = ws.open_workspace(path, read_only=True, actor="בודק")
    try:
        page = make_page(session)
        page.show_inactive.setChecked(True)
        page.select_person(live)
        ui.answer = True
        ui.editor_action = lambda d: d.accept()  # the read-only viewer's "Close"
        # buttons, shortcuts, menu callbacks and the viewer
        for button in (page.new_button, page.edit_button, page.archive_button):
            button.click()
        table = page.view.table
        table.setFocus()
        qtbot.keyClick(table, Qt.Key.Key_Delete)
        for target in (live, gone, None):
            for entry in page.context_entries(target):
                if entry is not None:
                    entry[1]()  # even disabled entries: the callbacks themselves must be safe
        qtbot.keyClick(table, Qt.Key.Key_Return)
        page.search.setText("דנה")
        page.search.flush()
        page.refresh()
        QApplication.sendEvent(page, QEvent(QEvent.Type.WindowActivate))
        viewer = PersonEditor(session, live)
        qtbot.addWidget(viewer)
        with pytest.raises(RMError):
            viewer.perform_save()
        with pytest.raises(RMError):
            PersonEditor(session).perform_save()
        assert ui.confirm_texts == [] and ui.errors == []
    finally:
        session.close()
    assert snapshot_dir(path) == before


# ------------------------------------------------------------------------------------------------ lifecycle


def test_theme_change_after_the_page_is_destroyed_raises_nothing(controller, bare_session, qtbot):
    """Closing the workspace destroys the pages; the long-lived controller must not call into a dead page."""
    page = PeoplePage(controller, bare_session)
    page.show()
    page.hide()
    page.deleteLater()
    del page
    gc.collect()
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    QApplication.processEvents()
    controller.theme_changed.emit()  # pytest-qt reports an exception raised in a slot as a failure
    QApplication.processEvents()


def test_extreme_page_sizes_do_not_raise(page, bare_session):
    add(bare_session, "דנה", email="d@lab.example", department="מחקר", role_title="חוקרת")
    page.refresh()
    for size in ((30, 30), (5000, 3000), (740, 510), (1, 1), (1100, 700)):
        page.resize(*size)
        QApplication.processEvents()
    assert page.visible_column_keys()[0] == "display_name"


def test_sorting_every_header_repeatedly_keeps_the_selected_person(page, bare_session):
    ids = [add(bare_session, f"אדם {n}", department=f"מח {n % 3}") for n in range(12)]
    page.refresh()
    page.select_person(ids[7])
    table = page.view.table
    for _ in range(3):
        for col in range(5):
            for order in (Qt.SortOrder.AscendingOrder, Qt.SortOrder.DescendingOrder):
                table.sortItems(col, order)
                assert page.selected_person_id() == ids[7]
                page.refresh()
                assert page.selected_person_id() == ids[7]


# ------------------------------------------------------------------------------------------------ search vs service

SEARCH_NAMES = [
    ("שׂרה בֶּן־דָּוִד", "Café"),
    ("İstanbul אורי", "Straße"),
    ("ﬁnance ＡＢＣ", "ǆ test"),
    ("ד״ר נועה מלכין", "גן־עדן"),
    ("יִשְׂרָאֵל ישראלי", "Mañana"),
    ("Zoë O'Brien", "R&D"),
    ("a.b-c d_e", "x+y"),
]


@pytest.mark.parametrize(
    "query",
    [
        "cafe", "CAFÉ", "Cafe\u0301", "strasse", "STRAßE", "istanbul", "İstanbul", "finance", "ﬁnance", "abc", "ＡＢＣ",
        "dz", "ǆ", "שרה", "ישראל", "ישראלי", "מלכינ", "ד\"ר", "ד״ר", "גן-עדן", "גן־עדן", "גן עדן", "zoe", "O’Brien",
        "o'brien", "r&d", "a.b", "d_e", "x+y", "mañana", "manana", "בן דוד", "בן-דוד", f"{LRM}cafe{LRM}", f"{RLM}שרה",
        "ש", "  ", "-", "'", "&", ".", "+", "é", "\u0301", "ך", "ם ", "ן", "ף", "ץ", "ZOË zoe",
    ],
)
def test_page_search_finds_exactly_who_the_service_finds(page, bare_session, query):
    ids = [add(bare_session, name, department=dept) for name, dept in SEARCH_NAMES]
    page.refresh()
    page.search.setText(query)
    page.search.flush()
    expected = {r["id"] for r in people.list_people(bare_session.conn, query=query)}
    assert set(ids_in_table(page)) == expected, query
    assert expected <= set(ids)


def test_search_text_typed_before_the_people_exist_applies_to_the_next_refresh(page, bare_session):
    page.search.setText("דנה")
    page.search.flush()
    add(bare_session, "דנה כהן")
    add(bare_session, "אבי לוי")
    page.refresh()
    assert [page.view.table.item(r, 0).text() for r in range(page.view.table.rowCount())
            if not page.view.table.isRowHidden(r)] == ["דנה כהן"]


def test_context_menu_on_a_row_for_a_person_deleted_meanwhile_is_empty_and_safe(page, bare_session):
    pid = add(bare_session, "אבי")
    add(bare_session, "דנה")
    page.refresh()
    table = page.view.table
    rect = table.visualItemRect(table.item(table.row_of(pid), 0))
    people.delete_person(bare_session, pid)
    table.customContextMenuRequested.emit(QPoint(rect.center()))  # the stale row is still on screen
    assert page.context_entries(pid) == []


# ------------------------------------------------------------------------------------------------ random walk

WALK_NAMES = [
    "דנה כהן", "אבי לוי", "<b>רונית</b>", "שָׁלוֹם עליכם", "Dana Cohen", f"{RLM}יוסי{LRM} בן־דוד", "ש" * 100,
    "א", "דנה כהן ", "רוני & רותי", "ד״ר נועה", "O'Brien", "אלון", "אלון ברוך", "תמר",
]
WALK_DEPARTMENTS = [None, "מחקר", "הנדסה", "מחקר ופיתוח", "R&D", "<i>איכות</i>"]
WALK_QUERIES = ["", "דנה", "אלון", "מחקר", "ש", "dana", "בן-דוד", "zzz", "ד״ר", "  ", "r&d"]


def check_page_invariants(page: PeoplePage, session, announced: list) -> None:
    table = page.view.table
    expected_all = {r["id"] for r in people.list_people(session.conn, include_archived=page.show_inactive.isChecked())}
    assert set(table._rows) == expected_all, "the table does not list the people the service lists"
    visible = set(table.ids())
    expected_visible = {
        r["id"]
        for r in people.list_people(session.conn, include_archived=page.show_inactive.isChecked(), query=page.search.text())
    }
    assert visible == expected_visible, f"search {page.search.text()!r}: table {sorted(visible)} service {sorted(expected_visible)}"
    selected = page.selected_person_id()
    assert selected is None or selected in visible
    assert (announced[-1] if announced else None) == selected, "person_selected is out of step with the selection"
    row = row_of(session, selected) if selected is not None else None
    if row is None:
        assert page.card.placeholder.isVisibleTo(page.card) and not page.card.content.isVisibleTo(page.card)
        assert not page.edit_button.isEnabled() and not page.archive_button.isEnabled()
    else:
        assert page.card.name_label.text() == row["display_name"]
        assert page.edit_button.isEnabled() and page.archive_button.isEnabled()
        want = t("common.restore" if row["archived_at"] else "common.archive")
        assert page.archive_button.text() == want
    assert page.count_label.text() == t(
        "widgets.shown_of_total", shown=table.visible_count(), total=table.total_count()
    ) or table.total_count() == 0
    assert page.view.showing_placeholder() == (table.visible_count() == 0)


@pytest.mark.parametrize("seed", [1, 2, 3, 4, 5, 6])
def test_random_walk_over_every_action_keeps_the_page_consistent(page, bare_session, ui, qtbot, seed):
    import random

    rng = random.Random(seed)
    announced: list = []
    page.person_selected.connect(announced.append)
    ui.editor_action = None

    def editor_script(dialog):
        name = rng.choice(WALK_NAMES)
        if dialog.person_id is None or rng.random() < 0.5:
            dialog.name_edit.setText(name)
        dialog.department_edit.setText(rng.choice(WALK_DEPARTMENTS) or "")
        dialog.email_edit.setText(rng.choice(["", "x@lab.example", "bad address", "Y@Lab.Example"]))
        if dialog.active_check is not None and rng.random() < 0.3:
            dialog.active_check.setChecked(not dialog.active_check.isChecked())
        if rng.random() < 0.8:
            dialog.save_button.click()
        if dialog.result() != QDialog.DialogCode.Accepted:
            ui.answer = True
            dialog.reject()

    ui.editor_action = editor_script
    table = page.view.table
    for step in range(120):
        action = rng.choice(
            ["new", "new", "edit", "archive", "restore", "toggle", "delete_key", "select", "select", "search",
             "inactive", "sort", "refresh", "activate", "behind_add", "behind_archive", "behind_delete", "clear_sel",
             "enter", "context"]
        )
        ui.answer = rng.random() < 0.7
        rows = people.list_people(bare_session.conn, include_archived=True)
        pick = rng.choice(rows)["id"] if rows else None
        if action == "new":
            page.new_person()
        elif action == "edit":
            page.edit_selected()
        elif action == "archive":
            page.archive_selected()
        elif action == "restore":
            page.restore_selected()
        elif action == "toggle":
            page.archive_button.click()
        elif action == "delete_key":
            table.setFocus()
            qtbot.keyClick(table, Qt.Key.Key_Delete)
        elif action == "select" and pick is not None:
            page.select_person(pick)
        elif action == "search":
            page.search.setText(rng.choice(WALK_QUERIES))
            page.search.flush()
        elif action == "inactive":
            page.show_inactive.setChecked(not page.show_inactive.isChecked())
        elif action == "sort":
            table.sortItems(rng.randrange(5), rng.choice([Qt.SortOrder.AscendingOrder, Qt.SortOrder.DescendingOrder]))
        elif action == "refresh":
            page.refresh()
        elif action == "activate":
            QApplication.sendEvent(page, QEvent(QEvent.Type.WindowActivate))
        elif action == "behind_add":
            try:
                add(bare_session, rng.choice(WALK_NAMES), department=rng.choice(WALK_DEPARTMENTS))
            except RMError:
                pass
        elif action == "behind_archive" and pick is not None:
            people.archive_person(bare_session, pick)
        elif action == "behind_delete" and pick is not None:
            try:
                people.delete_person(bare_session, pick)
            except RMError:
                pass
        elif action == "clear_sel":
            table.clearSelection()
        elif action == "enter":
            table.setFocus()
            qtbot.keyClick(table, Qt.Key.Key_Return)
        elif action == "context" and pick is not None:
            page.context_entries(pick)
        if action.startswith("behind_"):
            page.refresh()  # the page learns about changes at the next activation; the walk models that here
        check_page_invariants(page, bare_session, announced)
        assert not bare_session.conn.in_transaction
    assert ui.editors, "the walk never opened the editor"
    assert people.list_people(bare_session.conn, include_archived=True), "the walk never created anybody"


# ------------------------------------------------------------------------------------------------ real controller


def test_closing_the_workspace_while_the_people_page_is_shown_raises_nothing(controller, new_workspace, qtbot):
    path = new_workspace()
    session = ws.open_workspace(path, read_only=False, actor="בודק")
    add(session, "דנה כהן")
    controller.session = session
    controller._on_opened(session)
    main = controller.main
    qtbot.addWidget(main)
    keys = [main.sidebar.item(i).data(Qt.ItemDataRole.UserRole) for i in range(main.sidebar.count())]
    main.sidebar.setCurrentRow(keys.index("people"))
    QApplication.processEvents()
    people_page_widget = main._pages["people"]
    assert isinstance(people_page_widget, PeoplePage) and people_page_widget.isVisible()
    controller.close_workspace()  # the session is closed first; the hidden window dies on the next loop turn
    for _ in range(3):
        QApplication.processEvents()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    controller.apply_theme()  # theme change after the pages died
    QApplication.processEvents()
    assert controller.session is None


# ------------------------------------------------------------------------------------------------ focus and keyboard


def test_keyboard_navigation_continues_from_the_selected_row_after_a_reload(page, bare_session, qtbot):
    ids = [add(bare_session, f"אדם {n:02d}") for n in range(10)]
    page.refresh()
    table = page.view.table
    page.select_person(ids[4])
    table.setFocus()
    QApplication.sendEvent(page, QEvent(QEvent.Type.WindowActivate))  # back from another window
    qtbot.keyClick(table, Qt.Key.Key_Down)
    assert page.selected_person_id() == ids[5]
    page.refresh()
    qtbot.keyClick(table, Qt.Key.Key_Up)
    assert page.selected_person_id() == ids[4]


def test_reload_does_not_steal_the_focus_or_the_cursor_from_the_search_box(page, bare_session, qtbot):
    add(bare_session, "דנה")
    page.refresh()
    page.search.setFocus()
    page.search.setText("דנהxyz")
    page.search.setCursorPosition(2)
    page.search.flush()
    assert page.view.showing_placeholder()
    page.refresh()
    QApplication.sendEvent(page, QEvent(QEvent.Type.WindowActivate))
    assert page.search.hasFocus() and page.search.cursorPosition() == 2 and page.search.text() == "דנהxyz"


# ------------------------------------------------------------------------------------------------ real mouse and focus


def row_center(page: PeoplePage, person_id: int) -> QPoint:
    table = page.view.table
    return table.visualItemRect(table.item(table.row_of(person_id), 0)).center()


def test_real_mouse_click_selects_a_row_and_double_click_opens_that_persons_editor(page, bare_session, ui, qtbot):
    ids = [add(bare_session, f"אדם {n}") for n in range(6)]
    page.refresh()
    viewport = page.view.table.viewport()
    qtbot.mouseClick(viewport, Qt.MouseButton.LeftButton, pos=row_center(page, ids[3]))
    assert page.selected_person_id() == ids[3] and page.card.name_label.text() == "אדם 3"
    ui.editor_action = lambda d: d.reject()
    qtbot.mouseClick(viewport, Qt.MouseButton.LeftButton, pos=row_center(page, ids[1]))  # QTest needs the press first
    assert ui.editors == []  # a single click only selects
    qtbot.mouseDClick(viewport, Qt.MouseButton.LeftButton, pos=row_center(page, ids[1]))
    assert [d.person_id for d in ui.editors] == [ids[1]]
    assert page.selected_person_id() == ids[1]


def test_double_click_on_the_empty_area_below_the_rows_opens_nothing(page, bare_session, ui, qtbot):
    add(bare_session, "דנה")
    page.refresh()
    viewport = page.view.table.viewport()
    qtbot.mouseDClick(viewport, Qt.MouseButton.LeftButton, pos=QPoint(40, viewport.height() - 5))
    assert ui.editors == []


@pytest.mark.parametrize("edit", [False, True])
def test_editor_opens_with_the_cursor_in_the_name_field(bare_session, qtbot, edit):
    """The first thing a keyboard user does is type the name. The base dialog creates its buttons before the form
    rows, so unless the editor fixes it the focus (and the first Tab stops) sit on Save and Cancel."""
    dialog = PersonEditor(bare_session, add(bare_session, "דנה כהן") if edit else None)
    qtbot.addWidget(dialog)
    dialog.show()
    dialog.activateWindow()
    QApplication.processEvents()
    assert dialog.focusWidget() is dialog.name_edit, f"focus is on {type(dialog.focusWidget()).__name__}"


def test_a_plausible_long_email_does_not_make_the_whole_card_scroll_sideways(make_page, bare_session):
    """A 56-87 character academic address is valid and common. It cannot wrap at dots or @, so the card (300 px) gets
    a horizontal scroll range that drags every other value of the card along; the e-mail must instead stay inside
    the card (wrapped anywhere, or elided with the full address in a tooltip)."""
    email = "abraham.jonathan.levinstein.montgomery@department.experimental.physics.university.ac.il"
    pid = add(bare_session, "אברהם לוינשטיין", email=email)
    for size in ((1100, 700), (1366, 768)):
        page = make_page(bare_session, size)
        page.select_person(pid)
        for _ in range(3):
            QApplication.processEvents()
        hbar = page.detail_scroll.horizontalScrollBar()
        assert hbar.maximum() == 0, f"{size}: the card scrolls {hbar.maximum()} px sideways for an e-mail"


def test_emoji_and_combining_marks_in_names_are_searchable_and_shown(page, bare_session, ui):
    ui.editor_action = lambda d: (d.name_edit.setText("👩\u200d🔬 דנה d\u0301a\u0308na"), d.save_button.click())
    page.new_person()
    pid = page.selected_person_id()
    assert pid is not None and "🔬" in page.card.name_label.text()
    for query in ("🔬", "dana", "דנה"):
        page.search.setText(query)
        page.search.flush()
        assert pid in page.view.table.ids(), query
