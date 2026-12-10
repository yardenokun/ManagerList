"""Adversarial review, lens 1 (behaviour and robustness) of the classification page and its editors.

The page is driven like a hostile, hurried user: spammed keys, selections that went stale because the data changed
under them, hostile names (direction marks, blank-looking text, HTML, 120+ characters), 500 rows, read-only sessions
and a seeded random walk over every action. Nothing may open a real modal loop: every ``exec`` is replaced, a timer
closes any modal that still shows up (so a bug cannot hang the run), and the autouse fixture fails the test that
produced it.
"""

from __future__ import annotations

import os
import random
import sqlite3
import time
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, Qt, QTimer
from PySide6.QtGui import Qt as GuiQt
from PySide6.QtGui import QTextDocument
from PySide6.QtWidgets import QApplication, QDialog, QLabel, QMenu, QMessageBox

from helpers_classification import populate
from researchmanager.core import classification as c
from researchmanager.core import workspace as ws
from researchmanager.core.constants import STATES
from researchmanager.database.connection import tx
from researchmanager.errors import RMError
from researchmanager.i18n import t
from researchmanager.ui import dialogs
from researchmanager.ui.editors.classification_editors import (
    NamedItemDialog,
    ParentChooserDialog,
    StatusLabelDialog,
    SubjectDialog,
)
from researchmanager.ui.pages.classification import TAB_KEYS, ClassificationPage
from researchmanager.ui.widgets import classification_common as common
from researchmanager.ui.widgets.classification_common import ID_ROLE, KIND_ROLE

ALT = Qt.KeyboardModifier.AltModifier
DEL, UPK, DOWNK = Qt.Key.Key_Delete, Qt.Key.Key_Up, Qt.Key.Key_Down
LIST_KEYS = ("category", "tag", "priority")
LISTERS = {"category": c.list_categories, "tag": c.list_tags, "priority": c.list_priorities}
CREATORS = {"category": c.create_category, "tag": c.create_tag, "priority": c.create_priority}


# ------------------------------------------------------------------------------------------------ harness


@pytest.fixture(autouse=True)
def ui(monkeypatch, qtbot, rtl_app):
    """Recorders instead of modal boxes; any unscripted modal is closed by a timer and fails the test."""
    rec = SimpleNamespace(confirms=[], errors=[], answer=True, stray=[], menus=[])

    def confirm(parent, text, **kwargs):
        rec.confirms.append(text)
        return rec.answer

    def show_error(parent, error, **kwargs):
        rec.errors.append(error)

    def forbidden(*args, **kwargs):
        raise AssertionError("unexpected modal box")

    def stray_exec(self, *args, **kwargs):
        rec.stray.append(type(self).__name__)
        raise AssertionError(f"unscripted modal {type(self).__name__}.exec()")

    monkeypatch.setattr(dialogs, "confirm", confirm)
    monkeypatch.setattr(dialogs, "show_error", show_error)
    for name in ("info", "warn", "choose"):
        monkeypatch.setattr(dialogs, name, forbidden)
    for cls in (QDialog, QMenu, QMessageBox):
        monkeypatch.setattr(cls, "exec", stray_exec)
    monkeypatch.setattr(common, "popup_menu", lambda parent, pos, entries: rec.menus.append(list(entries)))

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
    assert rec.stray == [], f"a real modal loop was opened: {rec.stray}"


@pytest.fixture
def writable(bare_session):
    return bare_session


def make_page(controller, session, qtbot, size=(1100, 720)):
    widget = ClassificationPage(controller, session)
    qtbot.addWidget(widget)
    widget.resize(*size)
    widget.show()
    return widget


@pytest.fixture
def page(controller, writable, qtbot):
    return make_page(controller, writable, qtbot)


def script(monkeypatch, dialog_class, steps):
    """Replace ``dialog_class.exec``: run ``steps(dialog)`` on the real dialog, report how it ended."""
    opened = []

    def fake_exec(self):
        opened.append(self)
        steps(self)
        return int(self.result())

    monkeypatch.setattr(dialog_class, "exec", fake_exec)
    return opened


def type_and_save(name, record=None):
    """Dialog script: type a name, press Save, remember the inline error (and close an unsaved dialog)."""

    def steps(dialog):
        dialog.name_edit.setText(name)
        dialog.save_button.click()
        if record is not None:
            record.append((dialog.error_label.text() if not dialog.error_label.isHidden() else "", dialog.saved_id))
        if dialog.result() != QDialog.DialogCode.Accepted:
            dialog.reject()

    return steps


def live_names(session, key):
    lister = {
        **LISTERS,
        "status": c.list_status_labels,
        "subject": lambda conn, inc=False: c.list_subjects(conn, inc),
    }[key]
    rows = lister(session.conn, False)
    return [r["name"] if not hasattr(r, "children") else r.name for r in rows]


def table_names(tab):
    table = tab.view.table
    return [table.item(r, 0).text() for r in range(table.rowCount()) if not table.isRowHidden(r)]


def walk(tree):
    out = []

    def visit(item):
        out.append(item)
        for i in range(item.childCount()):
            visit(item.child(i))

    for i in range(tree.topLevelItemCount()):
        visit(tree.topLevelItem(i))
    return out


def visible_tree_names(tab):
    return [i.text(0) for i in walk(tab.tree) if not i.isHidden() and i.data(0, KIND_ROLE) != "group"]


def select_tree(tab, name):
    item = next(i for i in walk(tab.tree) if i.text(0) == name and i.data(0, KIND_ROLE) != "group")
    tab.tree.setCurrentItem(item)
    return int(item.data(0, ID_ROLE))


def select_row(tab, name):
    table = tab.view.table
    for row_id in table.ids(visible_only=False):
        if table.row_data(row_id)["name"] == name:
            assert tab.select_id(row_id)
            return row_id
    raise AssertionError(name)


def state_defaults(conn):
    rows = conn.execute(
        "SELECT semantic, COUNT(*) FROM status_label WHERE is_default = 1 AND archived_at IS NULL GROUP BY semantic"
    ).fetchall()
    return {r[0]: r[1] for r in rows}


def rendered(text: str, fmt) -> str:
    """The text a Qt label / message box would actually show for *text* under text format *fmt*."""
    rich = fmt == Qt.TextFormat.RichText or (fmt == Qt.TextFormat.AutoText and GuiQt.mightBeRichText(text))
    if not rich:
        return text
    doc = QTextDocument()
    doc.setHtml(text)
    return doc.toPlainText()


# ------------------------------------------------------------------------------------------------ hostile names

MARKED = "\u200f\u200eרכש\u202b\u2067"  # RLM, LRM, RLE, RLI around the word


@pytest.mark.parametrize("key", LIST_KEYS)
def test_direction_marks_are_stripped_from_the_stored_name_and_clash_with_the_plain_name(
    page, writable, monkeypatch, key
):
    tab = page.tab(key)
    saved: list = []
    script(monkeypatch, NamedItemDialog, type_and_save(MARKED, saved))
    tab.add()
    assert saved[0][1] is not None and live_names(writable, key) == ["רכש"], "marks must not be stored"
    assert table_names(tab) == ["רכש"]
    again: list = []
    script(monkeypatch, NamedItemDialog, type_and_save("רכש", again))
    tab.add()
    script(monkeypatch, NamedItemDialog, type_and_save(MARKED, again))
    tab.add()
    assert again == [(t("error.duplicate_name"), None)] * 2
    assert live_names(writable, key) == ["רכש"]


def test_subject_and_status_names_with_marks_clash_too(page, writable, monkeypatch):
    c.create_subject(writable, "כימיה")
    c.create_status_label(writable, "בבדיקה", "in_progress")
    page.refresh()
    seen: list = []
    script(monkeypatch, SubjectDialog, type_and_save("\u200fכימיה\u200e", seen))
    page.tab("subject").add_root()
    script(monkeypatch, StatusLabelDialog, type_and_save("\u202bבבדיקה\u202c", seen))
    page.tab("status").add()
    assert seen == [(t("error.duplicate_name"), None)] * 2


BUILDERS = {
    "category": lambda s: NamedItemDialog(s, "category"),
    "tag": lambda s: NamedItemDialog(s, "tag"),
    "priority": lambda s: NamedItemDialog(s, "priority"),
    "subject": lambda s: SubjectDialog(s),
    "status": lambda s: StatusLabelDialog(s),
}
COUNTERS = {
    "category": lambda s: len(c.list_categories(s.conn, True)),
    "tag": lambda s: len(c.list_tags(s.conn, True)),
    "priority": lambda s: len(c.list_priorities(s.conn, True)),
    "subject": lambda s: len(c.list_subjects(s.conn, True)),
    "status": lambda s: len(c.list_status_labels(s.conn, True)),
}


@pytest.mark.parametrize("key", list(BUILDERS))
@pytest.mark.parametrize(
    ("typed", "message"),
    [
        ("", "error.required"),
        ("   ", "error.required"),
        ("\u00a0\u3000", "error.required"),
        ("\u200f\u200e", "error.required"),
        ("\u2800", "error.required"),
        ("\u115f\u3164", "error.required"),
        ("\x07bell", "error.invalid_value"),
        ("a\x00b", "error.invalid_value"),
    ],
    ids=["empty", "spaces", "nbsp-ideographic", "marks-only", "braille-blank", "hangul-filler", "bell", "nul"],
)
def test_blank_looking_or_illegal_names_are_refused_inline_and_nothing_is_saved(writable, qtbot, key, typed, message):
    before = COUNTERS[key](writable)
    dialog = BUILDERS[key](writable)
    qtbot.addWidget(dialog)
    dialog.name_edit.setText(typed)
    dialog.save_button.click()
    assert dialog.error_label.text() == t(message) and not dialog.error_label.isHidden()
    assert dialog.saved_id is None and dialog.result() != QDialog.DialogCode.Accepted
    assert COUNTERS[key](writable) == before


@pytest.mark.parametrize("key", list(BUILDERS))
def test_name_length_boundary_120_accepted_121_refused_inline_marks_do_not_count(writable, qtbot, key):
    dialog = BUILDERS[key](writable)
    qtbot.addWidget(dialog)
    dialog.name_edit.setText("א" * 121)
    dialog.save_button.click()
    assert dialog.error_label.text() == t("error.too_long", limit=c.NAME_MAX) and dialog.saved_id is None
    assert COUNTERS[key](writable) == 0
    dialog.name_edit.setText("\u200f" * 3000 + "ב" * 120 + "\u200e" * 3000)
    dialog.save_button.click()
    assert dialog.saved_id is not None and dialog.error_label.isHidden()
    assert COUNTERS[key](writable) == 1


def test_a_120_character_name_is_listed_whole_and_every_tab_keeps_its_layout(page, writable, qtbot):
    long_name = "ש" * 60 + " " + "ל" * 59
    assert len(long_name) == 120
    c.create_category(writable, long_name)
    c.create_tag(writable, long_name)
    c.create_priority(writable, long_name)
    root = c.create_subject(writable, long_name)
    c.create_subject(writable, "ילד " + long_name[:110], parent_id=root)
    c.create_status_label(writable, long_name, "blocked")
    page.refresh()
    assert table_names(page.tab("category")) == [long_name]
    width_before = page.width()
    for key in TAB_KEYS:
        page.show_tab(key)
        qtbot.wait(5)
        assert page.minimumSizeHint().width() < 1000, f"{key}: a long name inflated the page minimum width"
    assert page.width() == width_before


def test_html_looking_subject_name_is_shown_literally_in_the_parent_row_of_the_editor(writable, qtbot):
    """DEFECT: SubjectDialog.parent_label is an auto-format QLabel, so a subject named <b>x</b> is shown as bold x."""
    parent = c.create_subject(writable, "<b>מודגש</b>")
    dialog = SubjectDialog(writable, parent_id=parent)
    qtbot.addWidget(dialog)
    label = dialog.parent_label
    assert "<b>מודגש</b>" in rendered(label.text(), label.textFormat())


def label_texts(dialog):
    return [(label.text(), label.textFormat()) for label in dialog.findChildren(QLabel)]


def test_html_looking_subject_name_is_shown_literally_in_the_move_dialog_intro(writable, qtbot):
    """DEFECT: the intro of ParentChooserDialog is an auto-format QLabel built from the subject's name."""
    subject = c.create_subject(writable, "<u>מסומן</u>")
    chooser = ParentChooserDialog(writable, subject_id=subject)
    qtbot.addWidget(chooser)
    shown = [rendered(text, fmt) for text, fmt in label_texts(chooser)]
    assert any("<u>מסומן</u>" in text for text in shown), shown


def test_html_looking_label_name_is_shown_literally_in_the_default_hint_of_the_status_editor(writable, qtbot):
    """DEFECT: the default hint of StatusLabelDialog is an auto-format QLabel built from a label's name."""
    c.create_status_label(writable, "<b>דחוף</b>", "waiting")
    dialog = StatusLabelDialog(writable, semantic="waiting")
    qtbot.addWidget(dialog)
    hint = dialog.default_hint
    assert "<b>דחוף</b>" in rendered(hint.text(), hint.textFormat())


def test_html_looking_name_is_shown_literally_in_the_archive_confirmation(page, writable, ui):
    """DEFECT: confirmation texts embed the raw name; dialogs._box auto-detects rich text, so <i>x</i> loses its tags."""
    c.create_category(writable, "<i>רכש</i>")
    page.refresh()
    tab = page.tab("category")
    tab.select_id(tab.view.table.ids()[0])
    tab.archive_selected()
    assert len(ui.confirms) == 1
    box = dialogs._box(None, QMessageBox.Icon.Question, "x", ui.confirms[0])
    assert "<i>רכש</i>" in rendered(box.text(), box.textFormat())


def test_braces_and_percent_signs_in_names_survive_the_confirmation_texts(page, writable, ui):
    c.create_category(writable, "{name} {usage} %s {0}")
    page.refresh()
    tab = page.tab("category")
    tab.select_id(tab.view.table.ids()[0])
    tab.archive_selected()
    assert "{name} {usage} %s {0}" in ui.confirms[0] and ui.errors == []


# ------------------------------------------------------------------------------------------------ search


@pytest.mark.parametrize("key", ["category", "tag", "priority", "subject", "status"])
def test_a_pasted_direction_mark_does_not_hide_the_match_on_any_tab(page, writable, key):
    """DEFECT (categories, tags, priorities): the search folds with store.norm, not classification.name_key."""
    if key == "subject":
        c.create_subject(writable, "דחוף")
    elif key == "status":
        c.create_status_label(writable, "דחוף", "waiting")
    else:
        CREATORS[key](writable, "דחוף")
    page.refresh()
    tab = page.tab(key)
    tab.search.setText("\u200fדחוף\u200e")
    tab.search.flush()
    shown = visible_tree_names(tab) if key in ("subject", "status") else table_names(tab)
    assert shown == ["דחוף"], "a Hebrew word pasted with an RLM must still find itself"


@pytest.mark.parametrize("key", ["category", "tag", "priority", "subject", "status"])
def test_search_treats_gershayim_and_ascii_quotes_alike_on_every_tab(page, writable, key):
    """DEFECT (categories, tags, priorities): same cause as above; the subject and status tabs already agree with the service."""
    name = "פרויקט ממ״ד"
    if key == "subject":
        c.create_subject(writable, name)
    elif key == "status":
        c.create_status_label(writable, name, "waiting")
    else:
        CREATORS[key](writable, name)
    page.refresh()
    tab = page.tab(key)
    tab.search.setText('ממ"ד')
    tab.search.flush()
    shown = visible_tree_names(tab) if key in ("subject", "status") else table_names(tab)
    assert shown == [name], "the services treat the two spellings as the same name; search must too"


@pytest.mark.parametrize("key", LIST_KEYS)
def test_search_matches_names_not_the_words_of_the_status_and_usage_columns(page, writable, key):
    """DEFECT (categories, tags, priorities): the filter looks at every cell, so 'פעיל', 'לא בשימוש', colour names and ranks match."""
    CREATORS[key](writable, "שימוש חוזר")
    CREATORS[key](writable, "דחוף")
    CREATORS[key](writable, "פעיל מאוד")
    page.refresh()
    tab = page.tab(key)
    tab.search.setText("שימוש")  # "לא בשימוש" is the usage cell of every unused row
    tab.search.flush()
    assert table_names(tab) == ["שימוש חוזר"]
    tab.search.setText("בארכיון")  # nothing is archived: a name search finds nothing
    tab.search.flush()
    assert table_names(tab) == []


# ------------------------------------------------------------------------------------------------ selection


def test_a_selection_hidden_by_the_search_cannot_be_edited_or_archived_blindly(page, writable, ui, qtbot):
    """DEFECT: filtering hides the selected row but it stays selected; Edit and Archive keep acting on it."""
    for name in ("רכש", "מחקר"):
        c.create_category(writable, name)
    page.refresh()
    tab = page.tab("category")
    select_row(tab, "רכש")
    tab.search.setText("זזזזז")
    tab.search.flush()
    assert tab.view.showing_no_results()
    assert tab.selected_id() is None or not (tab.edit_button.isEnabled() or tab.archive_button.isEnabled()), (
        "Edit / Archive stay live for a row that is not on screen"
    )
    tab.archive_selected()
    assert ui.confirms == [] and not c.list_categories(writable.conn, True)[0]["archived_at"]


def test_a_row_filtered_out_while_others_stay_visible_is_not_the_target_of_delete(page, writable, ui, qtbot):
    """DEFECT: same cause; the Delete key asks to archive a row that is not on screen."""
    ids = {n: c.create_category(writable, n) for n in ("רכש", "מחקר")}
    page.refresh()
    tab = page.tab("category")
    tab.select_id(ids["רכש"])
    tab.search.setText("מחקר")
    tab.search.flush()
    assert table_names(tab) == ["מחקר"]
    qtbot.keyClick(tab.view.table, DEL)
    assert ui.confirms == [], f"Delete asked about a row that is not on screen: {ui.confirms}"
    assert all(r["archived_at"] is None for r in c.list_categories(writable.conn))


def test_a_subject_hidden_by_the_search_cannot_be_archived_blindly(page, writable, ui):
    """DEFECT: same cause in the subject tree."""
    root = c.create_subject(writable, "כימיה")
    c.create_subject(writable, "ציוד")
    page.refresh()
    tab = page.tab("subject")
    select_tree(tab, "כימיה")
    tab.search.setText("זזזזז")
    tab.search.flush()
    assert tab.showing_no_results()
    assert tab.selected_id() is None or not (tab.edit_button.isEnabled() or tab.archive_button.isEnabled())
    tab.archive_selected()
    assert ui.confirms == [] and c.get_subject(writable.conn, root)["archived_at"] is None


def test_a_status_label_hidden_by_the_search_cannot_be_archived_blindly(page, writable, ui):
    """DEFECT: same cause in the status label tree."""
    c.create_status_label(writable, "בבדיקה", "in_progress")
    second = c.create_status_label(writable, "בביקורת", "in_progress")
    page.refresh()
    tab = page.tab("status")
    tab.select_id(second)
    tab.search.setText("זזזזז")
    tab.search.flush()
    assert tab.showing_no_results()
    assert tab.selected_id() is None or not (tab.edit_button.isEnabled() or tab.archive_button.isEnabled())
    tab.archive_selected()
    assert ui.confirms == [] and c.get_status_label(writable.conn, second)["archived_at"] is None


# ------------------------------------------------------------------------------------------------ parent chooser


def test_choosing_a_parent_for_an_archived_subject_without_touching_the_list_keeps_its_parent(
    writable, monkeypatch, qtbot
):
    """DEFECT: for a subject whose parent is archived the chooser preselects 'no parent', so a plain OK re-roots it."""
    parent = c.create_subject(writable, "אב")
    child = c.create_subject(writable, "ילד", parent_id=parent)
    c.archive_subject(writable, parent)  # archives the child with it
    dialog = SubjectDialog(writable, subject_id=child)
    qtbot.addWidget(dialog)
    script(monkeypatch, ParentChooserDialog, lambda chooser: chooser.accept())  # "OK" without picking anything
    dialog.choose_button.click()
    assert dialog.parent_id == parent, "pressing OK in the chooser silently turned the subject into a root"
    dialog.name_edit.setText("ילד חדש")
    dialog.save_button.click()
    assert c.get_subject(writable.conn, child)["parent_id"] == parent


def test_adding_a_child_at_the_deepest_level_is_refused_inline(page, writable, monkeypatch, ui):
    parent = None
    for level in range(c.MAX_SUBJECT_DEPTH):
        parent = c.create_subject(writable, f"רמה {level + 1}", parent_id=parent)
    page.refresh()
    tab = page.tab("subject")
    select_tree(tab, f"רמה {c.MAX_SUBJECT_DEPTH}")
    seen: list = []
    script(monkeypatch, SubjectDialog, type_and_save("עמוק מדי", seen))
    tab.add_child()
    assert seen == [(t("error.subject_too_deep", limit=c.MAX_SUBJECT_DEPTH), None)]
    assert len(c.list_subjects(writable.conn, True)) == c.MAX_SUBJECT_DEPTH and ui.errors == []


def test_names_with_emoji_and_odd_spacing_are_stored_tidy_listed_and_found(page, writable, monkeypatch):
    tab = page.tab("tag")
    saved: list = []
    script(monkeypatch, NamedItemDialog, type_and_save("  \U0001f9ea   בדיקת\t מעבדה \n ", saved))
    tab.add()
    assert saved[0][0] == "" and live_names(writable, "tag") == ["\U0001f9ea בדיקת מעבדה"]
    assert table_names(tab) == ["\U0001f9ea בדיקת מעבדה"]
    tab.search.setText("בדיקת  מעבדה")
    tab.search.flush()
    assert table_names(tab) == ["\U0001f9ea בדיקת מעבדה"]
    script(monkeypatch, NamedItemDialog, type_and_save("\U0001f9ea" * 120))
    tab.add()
    assert len(live_names(writable, "tag")) == 2, "120 emoji are 120 characters, not 240"


def test_collapsed_branches_stay_collapsed_through_every_kind_of_change(page, writable, monkeypatch):
    a = c.create_subject(writable, "א")
    c.create_subject(writable, "א1", parent_id=a)
    b = c.create_subject(writable, "ב")
    c.create_subject(writable, "ב1", parent_id=b)
    other = c.create_subject(writable, "ג")
    page.refresh()
    tab = page.tab("subject")
    item_a = next(i for i in walk(tab.tree) if i.text(0) == "א")
    tab.tree.collapseItem(item_a)

    def collapsed() -> bool:
        return not next(i for i in walk(tab.tree) if i.text(0) == "א").isExpanded()

    assert collapsed()
    select_tree(tab, "ג")
    script(monkeypatch, SubjectDialog, type_and_save("ג1"))
    tab.add_child()
    assert collapsed(), "adding below another subject re-opened a branch the user closed"
    c.update_subject(writable, other, {"name": "גג"})
    tab.refresh()
    assert collapsed()
    select_tree(tab, "גג")
    tab.archive_selected()
    assert collapsed()
    tab.show_archived.setChecked(True)
    assert collapsed()
    select_tree(tab, "גג")
    tab.restore_selected()
    assert collapsed()
    page.hide()
    page.show()
    assert collapsed()


# ------------------------------------------------------------------------------------------------ stale selections


def archive_behind_the_back(session, key, row_id):
    {
        "category": c.archive_category,
        "tag": c.archive_tag,
        "priority": c.archive_priority,
        "subject": c.archive_subject,
        "status": c.archive_status_label,
    }[key](session, row_id)


def test_moving_a_row_that_was_archived_elsewhere_is_reported_and_the_list_reloaded(page, writable, ui):
    ids = {n: c.create_category(writable, n) for n in ("א", "ב", "ג")}
    pr = {n: c.create_priority(writable, n) for n in ("גבוהה", "נמוכה", "זניחה")}
    page.refresh()
    for key, mapping, victim in (("category", ids, "ב"), ("priority", pr, "נמוכה")):
        tab = page.tab(key)
        tab.select_id(mapping[victim])
        assert tab.can_move("down") or tab.can_move("up")
        archive_behind_the_back(writable, key, mapping[victim])
        tab.move("up" if tab.can_move("up") else "down")
        assert ui.errors and ui.errors[-1].code == "archived_item"
        assert victim not in table_names(tab), "the list must have been reloaded after the refusal"
        ui.errors.clear()


def test_moving_a_subject_or_label_archived_elsewhere_is_reported(page, writable, ui):
    a = c.create_subject(writable, "א")
    b = c.create_subject(writable, "ב")
    first = c.create_status_label(writable, "בבדיקה", "in_progress")
    second = c.create_status_label(writable, "בביקורת", "in_progress")
    page.refresh()
    select_tree(page.tab("subject"), "ב")
    c.archive_subject(writable, b)
    page.tab("subject").move("up")
    assert ui.errors[-1].code == "archived_item"
    ui.errors.clear()
    tab = page.tab("status")
    tab.select_id(second)
    c.archive_status_label(writable, second)
    tab.move("up")
    assert ui.errors[-1].code == "archived_item" and a and first


@pytest.mark.parametrize("key", ["category", "tag", "priority", "subject", "status"])
def test_archiving_a_row_deleted_elsewhere_reports_it_and_never_raises(page, writable, ui, key):
    if key == "subject":
        victim = c.create_subject(writable, "עוזב")
        c.create_subject(writable, "נשאר")
    elif key == "status":
        c.create_status_label(writable, "נשאר", "blocked")
        victim = c.create_status_label(writable, "עוזב", "blocked")
    else:
        CREATORS[key](writable, "נשאר")
        victim = CREATORS[key](writable, "עוזב")
    page.refresh()
    tab = page.tab(key)
    tab.select_id(victim)
    assert tab.selected_id() == victim
    table = {"category": "category", "tag": "tag", "priority": "priority_level", "subject": "subject",
             "status": "status_label"}[key]
    writable.conn.execute(f"DELETE FROM {table} WHERE id = ?", (victim,))  # noqa: S608 - a test fixture, fixed names
    tab.archive_selected()
    assert ui.errors and ui.errors[-1].code == "entity_not_found"
    gone = visible_tree_names(tab) if key in ("subject", "status") else table_names(tab)
    assert "עוזב" not in gone and "נשאר" in gone


def test_adding_a_child_below_a_subject_archived_elsewhere_shows_the_refusal_inline(page, writable, monkeypatch, ui):
    parent = c.create_subject(writable, "אב")
    page.refresh()
    tab = page.tab("subject")
    select_tree(tab, "אב")
    c.archive_subject(writable, parent)
    seen: list = []
    script(monkeypatch, SubjectDialog, type_and_save("ילד", seen))
    tab.add_child()
    assert seen == [(t("error.archived_ref"), None)]
    assert [n.name for n in c.list_subjects(writable.conn, True)] == ["אב"] and ui.errors == []


def test_make_default_on_a_label_archived_elsewhere_is_reported(page, writable, ui):
    c.create_status_label(writable, "בבדיקה", "in_progress")
    spare = c.create_status_label(writable, "בביקורת", "in_progress")
    page.refresh()
    tab = page.tab("status")
    tab.select_id(spare)
    assert tab.default_button.isEnabled()
    c.archive_status_label(writable, spare)
    tab.set_default_selected()
    assert ui.errors[-1].code == "archived_ref"
    assert c.default_status_label(writable.conn, "in_progress")["name"] == "בבדיקה"


def test_the_chooser_reports_a_target_archived_elsewhere_inline(writable, qtbot):
    a, b = c.create_subject(writable, "א"), c.create_subject(writable, "ב")
    chooser = ParentChooserDialog(writable, subject_id=a)
    qtbot.addWidget(chooser)
    chooser.tree.setCurrentItem(chooser._by_id[b])
    c.archive_subject(writable, b)
    chooser.save_button.click()
    assert chooser.error_label.text() == t("error.archived_ref") and chooser.result() != QDialog.DialogCode.Accepted
    assert c.get_subject(writable.conn, a)["parent_id"] is None


def test_renaming_into_a_name_taken_elsewhere_in_the_meantime_is_refused_inline(page, writable, monkeypatch):
    first = c.create_tag(writable, "ישן")
    page.refresh()
    tab = page.tab("tag")
    c.create_tag(writable, "חדש")  # created by "another window" while the editor is about to be used
    seen: list = []

    def steps(dialog):
        dialog.name_edit.setText("חדש")
        dialog.save_button.click()
        seen.append(dialog.error_label.text())
        dialog.reject()

    script(monkeypatch, NamedItemDialog, steps)
    tab.edit(first)
    assert seen == [t("error.duplicate_name")] and c.get_tag(writable.conn, first)["name"] == "ישן"


# ------------------------------------------------------------------------------------------------ rapid input


def test_a_burst_of_delete_presses_asks_once_and_archives_one_row(page, writable, ui, qtbot):
    ids = {n: c.create_category(writable, n) for n in ("א", "ב", "ג")}
    page.refresh()
    tab = page.tab("category")
    tab.select_id(ids["ב"])
    for _ in range(6):
        qtbot.keyClick(tab.view.table, DEL)
    assert len(ui.confirms) == 1 and ui.errors == []
    assert [r["name"] for r in c.list_categories(writable.conn)] == ["א", "ג"]


@pytest.mark.parametrize("key", ["subject", "status"])
def test_a_burst_of_delete_presses_on_a_tree_archives_one_row(page, writable, ui, qtbot, key):
    if key == "subject":
        for n in ("א", "ב", "ג"):
            c.create_subject(writable, n)
    else:
        for n in ("א", "ב", "ג"):
            c.create_status_label(writable, n, "in_progress")
    page.refresh()
    tab = page.tab(key)
    if key == "subject":
        select_tree(tab, "ב")
    else:
        tab.select_id(next(r["id"] for r in c.list_status_labels(writable.conn) if r["name"] == "ב"))
    for _ in range(6):
        qtbot.keyClick(tab.tree, DEL)
    assert len(ui.confirms) == 1 and ui.errors == []
    assert sorted(live_names(writable, key)) == ["א", "ג"]


def test_declining_the_confirmation_leaves_everything_untouched_however_often_it_is_asked(page, writable, ui, qtbot):
    ids = {n: c.create_category(writable, n) for n in ("א", "ב")}
    page.refresh()
    ui.answer = False
    tab = page.tab("category")
    tab.select_id(ids["א"])
    before = writable.conn.total_changes
    for _ in range(4):
        qtbot.keyClick(tab.view.table, DEL)
    assert len(ui.confirms) == 4 and writable.conn.total_changes == before


def test_alt_down_burst_walks_a_priority_to_the_bottom_and_ranks_stay_contiguous(page, writable, ui, qtbot):
    ids = {n: c.create_priority(writable, n) for n in ("א", "ב", "ג", "ד")}
    page.refresh()
    tab = page.tab("priority")
    tab.select_id(ids["א"])
    for _ in range(9):
        qtbot.keyClick(tab.view.table, DOWNK, ALT)
    assert [r["name"] for r in c.list_priorities(writable.conn)] == ["ב", "ג", "ד", "א"]
    assert [r["rank"] for r in c.list_priorities(writable.conn)] == [1, 2, 3, 4]
    assert tab.selected_id() == ids["א"] and ui.errors == []
    for _ in range(9):
        qtbot.keyClick(tab.view.table, UPK, ALT)
    assert [r["name"] for r in c.list_priorities(writable.conn)] == ["א", "ב", "ג", "ד"] and ui.errors == []


@pytest.mark.parametrize(
    ("key", "modifier"),
    [
        (DEL, Qt.KeyboardModifier.ShiftModifier),
        (DEL, Qt.KeyboardModifier.ControlModifier),
        (DEL, ALT),
        (DOWNK, Qt.KeyboardModifier.NoModifier),
        (DOWNK, Qt.KeyboardModifier.ControlModifier | ALT),
        (UPK, Qt.KeyboardModifier.ShiftModifier | ALT),
    ],
    ids=["shift-del", "ctrl-del", "alt-del", "plain-down", "ctrl-alt-down", "shift-alt-up"],
)
def test_near_miss_key_chords_do_not_archive_or_reorder(page, writable, ui, qtbot, key, modifier):
    ids = {n: c.create_priority(writable, n) for n in ("א", "ב", "ג")}
    page.refresh()
    tab = page.tab("priority")
    tab.select_id(ids["ב"])
    before = writable.conn.total_changes
    qtbot.keyClick(tab.view.table, key, modifier)
    assert ui.confirms == [] and writable.conn.total_changes == before


def test_delete_typed_into_the_search_box_edits_the_search_and_archives_nothing(page, writable, ui, qtbot):
    ids = {n: c.create_category(writable, n) for n in ("רכש", "מחקר")}
    page.refresh()
    tab = page.tab("category")
    tab.select_id(ids["רכש"])
    tab.search.setText("מחק")
    qtbot.keyClick(tab.search, Qt.Key.Key_Home)
    qtbot.keyClick(tab.search, DEL)
    assert tab.search.text() == "חק" and ui.confirms == []
    assert all(r["archived_at"] is None for r in c.list_categories(writable.conn))


def test_enter_in_the_name_field_saves_and_escape_asks_before_discarding(writable, ui, qtbot):
    dialog = NamedItemDialog(writable, "tag")
    qtbot.addWidget(dialog)
    dialog.show()
    dialog.name_edit.setFocus()
    dialog.name_edit.setText("חדשה")
    ui.answer = False  # "keep editing"
    qtbot.keyClick(dialog, Qt.Key.Key_Escape)
    assert dialog.isVisible() and len(ui.confirms) == 1 and not c.list_tags(writable.conn)
    qtbot.keyClick(dialog.name_edit, Qt.Key.Key_Return)
    assert dialog.result() == QDialog.DialogCode.Accepted and [r["name"] for r in c.list_tags(writable.conn)] == ["חדשה"]


def test_a_failed_save_clears_its_message_as_soon_as_the_user_types_again(writable, qtbot):
    c.create_tag(writable, "קיים")
    dialog = NamedItemDialog(writable, "tag")
    qtbot.addWidget(dialog)
    dialog.name_edit.setText("קיים")
    dialog.save_button.click()
    assert not dialog.error_label.isHidden()
    dialog.name_edit.setText("קיים 2")
    assert dialog.error_label.isHidden()
    dialog.save_button.click()
    assert dialog.saved_id is not None and len(c.list_tags(writable.conn)) == 2


def test_a_custom_colour_survives_a_rename_and_the_no_colour_swatch_clears_it(page, writable, monkeypatch):
    row = c.create_category(writable, "מותאם", color="#123456")
    page.refresh()
    tab = page.tab("category")
    assert "#123456" in tab.view.table.row_data(row)["color_name"]
    script(monkeypatch, NamedItemDialog, type_and_save("מותאם ב"))
    tab.edit(row)
    assert c.get_category(writable.conn, row)["color"] == "#123456", "renaming must not reset an unusual colour"

    def clear(dialog):
        dialog.color_picker._buttons[None].click()
        dialog.save_button.click()

    script(monkeypatch, NamedItemDialog, clear)
    tab.edit(row)
    assert c.get_category(writable.conn, row)["color"] is None
    assert tab.view.table.row_data(row)["color_name"] == t("color.none")


def test_a_sorted_tag_list_keeps_its_order_and_selects_the_new_tag(page, writable, monkeypatch):
    for name in ("בננה", "אבטיח", "דובדבן"):
        c.create_tag(writable, name)
    page.refresh()
    tab = page.tab("tag")
    tab.view.table.sortItems(0, Qt.SortOrder.DescendingOrder)
    assert table_names(tab) == ["דובדבן", "בננה", "אבטיח"]
    saved: list = []
    script(monkeypatch, NamedItemDialog, type_and_save("גזר", saved))
    tab.add()
    assert table_names(tab) == ["דובדבן", "גזר", "בננה", "אבטיח"]
    assert tab.selected_id() == saved[0][1]


# ------------------------------------------------------------------------------------------------ status labels


@pytest.mark.parametrize("order", [(0, 1, 2), (2, 1, 0), (1, 2, 0), (1, 0, 2)])
def test_the_archive_confirmation_names_the_label_the_service_really_promotes(page, writable, ui, order):
    """Whatever the order of the labels, the successor named in the question is the one that becomes the default."""
    ids = [c.create_status_label(writable, name, "waiting") for name in ("תווית ג", "תווית א", "תווית ב")]
    c.reorder_status_labels(writable, [ids[i] for i in order])
    page.refresh()
    default = c.default_status_label(writable.conn, "waiting")
    assert default["id"] == ids[0]
    page.tab("status").select_id(default["id"])
    page.tab("status").archive_selected()
    promoted = c.default_status_label(writable.conn, "waiting")
    assert promoted is not None and promoted["id"] != default["id"]
    assert f'"{promoted["name"]}"' in ui.confirms[0]
    assert state_defaults(writable.conn) == {"waiting": 1}


def test_the_default_checkbox_survives_a_round_trip_through_other_states(writable, qtbot):
    a = c.create_status_label(writable, "ממתין א", "waiting")
    c.create_status_label(writable, "חסום א", "blocked")
    dialog = StatusLabelDialog(writable, semantic="waiting")
    qtbot.addWidget(dialog)
    box = dialog.default_box
    assert box.isEnabled() and not box.isChecked()
    box.setChecked(True)  # the user wants this one to replace "ממתין א"
    dialog.state_combo.set_value("on_hold")  # a state without labels: forced on
    assert box.isChecked() and not box.isEnabled()
    dialog.state_combo.set_value("blocked")
    assert box.isEnabled()
    dialog.state_combo.set_value("waiting")
    assert box.isEnabled() and box.isChecked(), "the wish to replace the default was lost on the way"
    dialog.name_edit.setText("ממתין ב")
    dialog.save_button.click()
    assert c.default_status_label(writable.conn, "waiting")["id"] == dialog.saved_id
    assert c.get_status_label(writable.conn, a)["is_default"] == 0
    assert state_defaults(writable.conn)["waiting"] == 1


def test_status_actions_on_a_group_header_and_the_empty_note_do_nothing(page, writable, ui, qtbot, monkeypatch):
    c.create_status_label(writable, "בבדיקה", "in_progress")
    page.refresh()
    tab = page.tab("status")
    header = tab.tree.topLevelItem(0)
    note = header.child(0)
    assert note.data(0, KIND_ROLE) == "note"
    opened = script(monkeypatch, StatusLabelDialog, lambda d: d.reject())
    before = writable.conn.total_changes
    for item in (header, note):
        tab.tree.setCurrentItem(item)
        for key, mod in ((DEL, Qt.KeyboardModifier.NoModifier), (UPK, ALT), (DOWNK, ALT), (Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier)):
            qtbot.keyClick(tab.tree, key, mod)
        tab.edit_selected()
        tab.set_default_selected()
        tab.archive_selected()
        tab.toggle_archive()
        tab.move("up")
        assert tab.selected_id() is None
        assert not any(b.isEnabled() for b in (tab.edit_button, tab.default_button, tab.archive_button))
    assert ui.confirms == [] and ui.errors == [] and not opened and writable.conn.total_changes == before


def test_context_menus_on_headers_notes_and_blank_areas_only_offer_adding(page, writable):
    c.create_status_label(writable, "בבדיקה", "in_progress")
    page.refresh()
    tab = page.tab("status")
    header, note = tab.tree.topLevelItem(0), tab.tree.topLevelItem(0).child(0)
    for item in (header, note, None):
        assert [e[0] for e in tab.menu_entries(item)] == [t("clsui.status.add")]


# ------------------------------------------------------------------------------------------------ the real seed


def test_the_page_over_a_seeded_workspace_lists_every_state_and_protects_the_only_label(controller, session, qtbot, ui):
    widget = make_page(controller, session, qtbot)
    status = widget.tab("status")
    assert {r["semantic"] for r in c.list_status_labels(session.conn)} == set(STATES)
    assert all(count == 1 for count in state_defaults(session.conn).values()) and len(state_defaults(session.conn)) == 7
    for key in LIST_KEYS:
        assert table_names(widget.tab(key)) == live_names(session, key)
    assert live_names(session, "category") and live_names(session, "priority")
    only = {}
    for row in c.list_status_labels(session.conn):
        only.setdefault(row["semantic"], []).append(row["id"])
    singles = [ids[0] for ids in only.values() if len(ids) == 1]
    for label_id in singles:
        status.select_id(label_id)
        before = session.conn.total_changes
        status.archive_selected()
        assert ui.errors[-1].code == "state_needs_label" and session.conn.total_changes == before
        assert c.get_status_label(session.conn, label_id)["archived_at"] is None
        ui.errors.clear()
    assert singles, "the seed gives at least one state a single label"


# ------------------------------------------------------------------------------------------------ read-only


def snapshot_files(path) -> list[str]:
    return sorted(os.listdir(os.path.dirname(path)))


def action_buttons(tab):
    """Every push button of the tab's action row plus the move strip."""
    found = [tab.actions.itemAt(i).widget() for i in range(tab.actions.count())]
    found = [w for w in found if w is not None]
    if tab.move_strip is not None:
        found += [tab.move_up_button, tab.move_down_button]
    return found


def focus_target(tab):
    return tab.tree if hasattr(tab, "tree") else tab.view.table


def row_ids(tab):
    if hasattr(tab, "tree"):
        return [int(i.data(0, ID_ROLE)) for i in walk(tab.tree) if i.data(0, KIND_ROLE) not in ("group", "note")]
    return tab.view.table.ids(visible_only=False)


def test_a_read_only_page_survives_every_mutating_entry_point_with_zero_writes(
    controller, make_workspace, qtbot, ui, monkeypatch
):
    path = make_workspace(seed=None)
    writer = ws.open_workspace(path, read_only=False, actor="בודק")
    populate(writer)
    c.archive_tag(writer, c.list_tags(writer.conn)[0]["id"])
    c.archive_subject(writer, c.list_subjects(writer.conn)[-1].id)
    writer.close()
    files_before = snapshot_files(path)
    session = ws.open_workspace(path, read_only=True, actor="בודק")
    try:
        widget = make_page(controller, session, qtbot)
        views: list = []

        def view(dialog):
            views.append(type(dialog).__name__)
            assert dialog.read_only and dialog.save_button is None
            dialog.accept()  # even "accept" must not save

        for cls in (NamedItemDialog, SubjectDialog, StatusLabelDialog, ParentChooserDialog):
            script(monkeypatch, cls, view)
        for key in TAB_KEYS:
            tab = widget.show_tab(key)
            tab.show_archived.setChecked(True)
            ids = row_ids(tab)
            assert ids, key
            for row_id in ids:
                tab.select_id(row_id)
                assert not any(b.isEnabled() for b in action_buttons(tab)), f"{key}: a mutating button is live"
                for chord, mod in ((DEL, Qt.KeyboardModifier.NoModifier), (UPK, ALT), (DOWNK, ALT)):
                    qtbot.keyClick(focus_target(tab), chord, mod)
                for name in ("archive_selected", "restore_selected", "toggle_archive", "move_selected",
                             "set_default_selected"):
                    if hasattr(tab, name):
                        getattr(tab, name)()
                tab.move("up")
                tab.move("down")
                menu = tab.menu_entries(row_id if hasattr(tab, "view") else tab.find_item(row_id))
                for entry in menu:
                    if entry is not None and entry[0] != t("clsui.view"):
                        assert entry[2] is False, f"{key}: '{entry[0]}' is live in a read-only session"
                        entry[1]()  # even a disabled entry's callback must be harmless
            for name in ("add", "add_root", "add_child", "edit_selected"):
                if hasattr(tab, name):
                    getattr(tab, name)()
            if hasattr(tab, "empty"):
                assert not tab.empty.action_button.isEnabled() or not tab.showing_placeholder()
        widget.hide()
        widget.show()
        widget.refresh()
        assert session.conn.total_changes == 0
        assert ui.confirms == [] and ui.errors == []
        assert snapshot_files(path) == files_before, "a read-only session left a file behind"
        assert views, "viewing must stay possible"
    finally:
        session.close()


def test_read_only_editors_stay_read_only_even_when_asked_to_be_writable(ro_session, qtbot):
    dialogs_under_test = (
        NamedItemDialog(ro_session, "category", read_only=False),
        SubjectDialog(ro_session, read_only=False),
        StatusLabelDialog(ro_session, read_only=False),
        ParentChooserDialog(ro_session, read_only=False),
    )
    for dialog in dialogs_under_test:
        qtbot.addWidget(dialog)
        assert dialog.read_only and dialog.save_button is None
        inputs = dialog.tree if isinstance(dialog, ParentChooserDialog) else dialog.name_edit
        assert not inputs.isEnabled()
        dialog.accept()  # the only way out of a read-only editor is to close it
        assert dialog.result() != QDialog.DialogCode.Accepted
        assert getattr(dialog, "saved_id", None) is None
    assert ro_session.conn.total_changes == 0


# ------------------------------------------------------------------------------------------------ dialog hygiene


def test_finished_editors_are_not_kept_alive_as_children_of_the_tab(page, writable, monkeypatch):
    """DEFECT: run_dialog never deletes the editor, so every add / edit leaves one more dialog under the tab."""
    tab = page.tab("category")
    for n in range(4):
        script(monkeypatch, NamedItemDialog, type_and_save(f"קטגוריה {n}"))
        tab.add()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    leftovers = tab.findChildren(QDialog)
    assert len(c.list_categories(writable.conn)) == 4
    assert leftovers == [], f"{len(leftovers)} finished dialogs are still alive (they pile up with every use)"


# ------------------------------------------------------------------------------------------------ 500 rows


def bulk(session, make, count):
    with tx(session.conn):
        return [make(i) for i in range(count)]


@pytest.mark.parametrize("key", LIST_KEYS)
def test_five_hundred_rows_list_search_select_and_archive(controller, writable, qtbot, ui, key):
    bulk(writable, lambda i: CREATORS[key](writable, f"פריט {i:03d}"), 500)
    started = time.perf_counter()
    widget = make_page(controller, writable, qtbot)
    tab = widget.tab(key)
    assert len(table_names(tab)) == 500 and tab.view.table.total_count() == 500
    tab.search.setText("פריט 007")
    tab.search.flush()
    assert table_names(tab) == ["פריט 007"]
    tab.search.setText("")
    tab.search.flush()
    last = LISTERS[key](writable.conn)[-1]["id"]
    assert tab.select_id(last) and tab.selected_id() == last
    tab.archive_selected()
    assert len(ui.confirms) == 1 and len(table_names(tab)) == 499
    widget.refresh()
    assert len(table_names(tab)) == 499
    assert time.perf_counter() - started < 20, "500 rows made the page unusably slow"


def test_five_hundred_subjects_expand_collapse_search_and_archive_a_big_branch(controller, writable, qtbot, ui):
    with tx(writable.conn):
        roots = [c.create_subject(writable, f"שורש {i:02d}") for i in range(25)]
        for r in roots:
            for j in range(19):
                c.create_subject(writable, f"ענף {j:02d}", parent_id=r)
    started = time.perf_counter()
    widget = make_page(controller, writable, qtbot)
    tab = widget.tab("subject")
    assert len(walk(tab.tree)) == 500
    tab.search.setText("ענף 07")
    tab.search.flush()
    assert len(visible_tree_names(tab)) == 25 + 25, "25 matches and their 25 parents"
    tab.search.setText("")
    tab.search.flush()
    tab.tree.collapseAll()
    widget.refresh()
    assert all(not tab.tree.topLevelItem(i).isExpanded() for i in range(25)), "collapsed branches stay collapsed"
    select_tree(tab, "שורש 03")
    tab.archive_selected()
    assert "19" in ui.confirms[0]
    assert len(c.list_subjects(writable.conn)) == 500 - 20
    assert time.perf_counter() - started < 20


def test_five_hundred_status_labels_keep_one_default_per_state(controller, writable, qtbot, ui):
    with tx(writable.conn):
        for i in range(500):
            c.create_status_label(writable, f"תווית {i:03d}", STATES[i % 7])
    widget = make_page(controller, writable, qtbot)
    tab = widget.tab("status")
    assert len([i for i in walk(tab.tree) if i.data(0, KIND_ROLE) == "label"]) == 500
    assert state_defaults(writable.conn) == dict.fromkeys(STATES, 1)
    default = c.default_status_label(writable.conn, "blocked")
    tab.select_id(default["id"])
    tab.archive_selected()
    assert state_defaults(writable.conn) == dict.fromkeys(STATES, 1) and ui.errors == []
    assert c.default_status_label(writable.conn, "blocked")["id"] != default["id"]


# ------------------------------------------------------------------------------------------------ random walk

NAME_POOL = [
    "רכש", "מחקר", "פיתוח", "דחוף", "\u200fרכש", "מחקר\u200e", "ממ״ד", 'ממ"ד', "<b>כן</b>", "{name}", "א" * 120,
    "א" * 121, "", "   ", "\u200f", "ל\x07ל", "שָׁלוֹם", "שלום", "x" * 30, "ט", "י", "כ", "מ", "נ", "ס", "ע", "פ",
]
SEARCH_POOL = ["", "רכש", "\u200fרכש", "מחק", 'ממ"ד', "זזזז", "ב", "דחוף ", "<b>"]
TABLES = {"category": "category", "tag": "tag", "priority": "priority_level", "subject": "subject",
          "status": "status_label"}
RESTORERS = {"category": c.restore_category, "tag": c.restore_tag, "priority": c.restore_priority,
             "subject": c.restore_subject, "status": c.restore_status_label}
UPDATERS = {"category": c.update_category, "tag": c.update_tag, "priority": c.update_priority,
            "subject": c.update_subject, "status": c.update_status_label}


class Walker:
    """A seeded random walk over every user-visible action plus changes made "by another window"."""

    def __init__(self, widget, session, ui, qtbot, monkeypatch, rng):
        self.widget, self.session, self.ui, self.qtbot, self.rng = widget, session, ui, qtbot, rng
        self.log: list[str] = []
        self.dialogs_run = 0
        self.stale = dict.fromkeys(TAB_KEYS, False)  # True from a change "elsewhere" until the tab reloads
        for cls in (NamedItemDialog, StatusLabelDialog, SubjectDialog, ParentChooserDialog):
            script(monkeypatch, cls, self.drive)
        for key in TAB_KEYS:
            self.watch_reloads(key)

    def watch_reloads(self, key):
        tab = self.widget.tab(key)
        original = tab.refresh

        def counted():
            original()
            self.stale[key] = False

        tab.refresh = counted

    def pick(self, seq):
        return seq[self.rng.randrange(len(seq))]

    # -- scripted dialogs: type something hostile, maybe pick a colour / parent, then Save or Cancel
    def drive(self, dialog):
        self.dialogs_run += 1
        if not dialog.read_only:
            if hasattr(dialog, "name_edit") and self.rng.random() < 0.9:
                dialog.name_edit.setText(self.pick(NAME_POOL))
            if hasattr(dialog, "color_picker") and self.rng.random() < 0.4:
                dialog.color_picker._buttons[self.pick(list(dialog.color_picker._buttons))].click()
            if isinstance(dialog, SubjectDialog) and dialog.subject_id is not None and self.rng.random() < 0.5:
                dialog.parent_id = self.pick([None, *[n.id for n in c.list_subjects(self.session.conn, True)]])
            if isinstance(dialog, ParentChooserDialog):
                dialog.tree.setCurrentItem(self.pick(list(dialog._by_id.values())))
            if isinstance(dialog, StatusLabelDialog) and dialog.label_id is None and self.rng.random() < 0.5:
                dialog.state_combo.set_value(self.pick(STATES))
            if hasattr(dialog, "default_box") and dialog.default_box.isEnabled() and self.rng.random() < 0.5:
                dialog.default_box.setChecked(not dialog.default_box.isChecked())
        if self.rng.random() < 0.75:
            dialog.save_button.click() if dialog.save_button is not None else dialog.accept()
        if dialog.result() != QDialog.DialogCode.Accepted:
            dialog.reject()

    # -- helpers
    def tab(self):
        return self.widget.current_tab()

    def key(self):
        return TAB_KEYS[self.widget.tabs.currentIndex()]

    @staticmethod
    def focus(tab):
        return tab.tree if hasattr(tab, "tree") else tab.view.table

    def select_something(self, tab):
        if hasattr(tab, "tree"):
            items = walk(tab.tree)
            if items:
                tab.tree.setCurrentItem(self.pick(items))
        else:
            ids = tab.view.table.ids(visible_only=False)
            if ids:
                tab.select_id(self.pick(ids))

    def rows(self, key):
        conn = self.session.conn
        rows = {
            "category": c.list_categories(conn, True), "tag": c.list_tags(conn, True),
            "priority": c.list_priorities(conn, True), "status": c.list_status_labels(conn, True),
            "subject": c.list_subjects(conn, True),
        }[key]
        return [r.id if hasattr(r, "children") else r["id"] for r in rows]

    def other_window(self):
        """A change that bypasses the page entirely, aimed at the selected row when there is one."""
        key, tab = self.key(), self.tab()
        ids = self.rows(key)
        if not ids:
            return
        target = tab.selected_id() if tab.selected_id() in ids and self.rng.random() < 0.8 else self.pick(ids)
        self.stale[key] = True
        try:
            self.mutate_elsewhere(key, target, self.rng.randrange(6))
        except RMError:
            pass  # the service refused the other window's request: nothing changed, nothing to report

    def mutate_elsewhere(self, key, row_id, choice):
        conn, session = self.session.conn, self.session
        if choice in (0, 4):
            archive_behind_the_back(session, key, row_id)
        elif choice == 1:
            RESTORERS[key](session, row_id)
        elif choice == 2:
            UPDATERS[key](session, row_id, {"name": self.pick(NAME_POOL)})
        elif choice == 3:
            if key == "subject":
                c.create_subject(session, self.pick(NAME_POOL), parent_id=self.pick([None, row_id]))
            elif key == "status":
                c.create_status_label(session, self.pick(NAME_POOL), self.pick(STATES))
            else:
                CREATORS[key](session, self.pick(NAME_POOL))
        elif key in ("category", "tag", "subject"):
            with tx(conn):  # a hard delete, as an older build or an import might have done
                conn.execute(f"DELETE FROM {TABLES[key]} WHERE id = ?", (row_id,))  # noqa: S608
        else:
            c.reorder_priorities(session, self.rows(key)[::-1]) if key == "priority" else None

    # -- one random user action
    def ui_action(self):
        tab, key = self.tab(), self.key()
        focus = self.focus(tab)
        actions = [
            ("select", lambda: self.select_something(tab)),
            ("delete", lambda: self.qtbot.keyClick(focus, DEL)),
            ("alt-up", lambda: self.qtbot.keyClick(focus, UPK, ALT)),
            ("alt-down", lambda: self.qtbot.keyClick(focus, DOWNK, ALT)),
            ("enter", lambda: self.qtbot.keyClick(focus, Qt.Key.Key_Return)),
            ("add", lambda: tab.add_root() if key == "subject" else tab.add()),
            ("archive-button", tab.archive_button.click),
            ("edit-button", tab.edit_button.click),
            ("show-archived", lambda: tab.show_archived.setChecked(not tab.show_archived.isChecked())),
            ("search", lambda: (tab.search.setText(self.pick(SEARCH_POOL)), tab.search.flush())),
            ("clear-search", tab.search.clear),
            ("refresh", self.widget.refresh),
            ("hide-show", lambda: (self.widget.hide(), self.widget.show())),
            ("menu", lambda: self.menu_entry(tab)),
        ]
        if key == "status":
            actions += [("set-default", tab.default_button.click)] * 2
        if key == "subject":
            actions += [("add-child", tab.add_child_button.click), ("move-parent", tab.move_button.click)] * 2
        name, run = self.pick(actions)
        run()
        return f"{key}:{name}"

    def menu_entry(self, tab):
        row_id = tab.selected_id()
        if row_id is None:
            return
        target = tab.find_item(row_id) if hasattr(tab, "tree") else row_id
        live = [e for e in tab.menu_entries(target) if e is not None and e[2]]
        if live:
            self.pick(live)[1]()

    def step(self):
        self.ui.answer = self.rng.random() < 0.7
        roll = self.rng.random()
        if roll < 0.12:
            self.widget.show_tab(self.pick(TAB_KEYS))
            return "switch"
        if roll < 0.30:  # change the data under the user's feet, then let them act on the stale selection
            self.other_window()
            return f"{self.key()}:other-window>{self.ui_action()}"
        return self.ui_action()

    def invariants(self):
        conn = self.session.conn
        defaults = state_defaults(conn)
        assert all(count == 1 for count in defaults.values()), "a state has two defaults"
        for state in STATES:
            if c.list_status_labels(conn, semantic=state):
                assert state in defaults, f"{state} lost its default"
        ranks = [r["rank"] for r in c.list_priorities(conn)]
        assert ranks == list(range(1, len(ranks) + 1)), "priority ranks are no longer 1..n"
        key, tab = self.key(), self.tab()
        selected = tab.selected_id()
        assert selected is None or isinstance(selected, int)
        if not self.stale[key]:  # the tab reloaded after the last change elsewhere: it must show the truth
            assert self.shown_ids(key) == self.wanted_ids(key), f"{key}: the tab shows rows that differ from the DB"
            assert selected is None or selected in self.wanted_ids(key), f"{key}: selection names a missing row"

    def shown_ids(self, key):
        tab = self.widget.tab(key)
        if key in ("subject", "status"):
            return {int(i.data(0, ID_ROLE)) for i in walk(tab.tree) if i.data(0, KIND_ROLE) in (None, "label")}
        return set(tab.view.table.ids(visible_only=False))

    def wanted_ids(self, key):
        inc = self.widget.tab(key).show_archived.isChecked()
        conn = self.session.conn
        if key == "subject":
            return {n.id for n in c.list_subjects(conn, inc)}
        if key == "status":
            return {r["id"] for r in c.list_status_labels(conn, inc)}
        return {r["id"] for r in LISTERS[key](conn, inc)}

    def consistent_after_refresh(self):
        """After a refresh every tab shows exactly what the database holds (archived rows only when asked)."""
        self.widget.refresh()
        conn = self.session.conn
        for key in TAB_KEYS:
            tab = self.widget.tab(key)
            tab.search.clear()
            tab.search.flush()
            inc = tab.show_archived.isChecked()
            if key in ("subject", "status"):
                shown = {int(i.data(0, ID_ROLE)) for i in walk(tab.tree) if i.data(0, KIND_ROLE) in (None, "label")}
                want = (
                    {n.id for n in c.list_subjects(conn, inc)} if key == "subject"
                    else {r["id"] for r in c.list_status_labels(conn, inc)}
                )
            else:
                shown = set(tab.view.table.ids(visible_only=False))
                want = {r["id"] for r in LISTERS[key](conn, inc)}
            assert shown == want, f"{key}: the tab shows {shown ^ want} wrongly"


@pytest.mark.parametrize("seed", [1, 2, 3, 4, 5, 6])
def test_random_walk_of_hostile_actions_never_raises_and_never_corrupts(
    controller, writable, qtbot, ui, monkeypatch, seed
):
    populate(writable)
    widget = make_page(controller, writable, qtbot)
    walker = Walker(widget, writable, ui, qtbot, monkeypatch, random.Random(seed))
    for n in range(150):
        with qtbot.captureExceptions() as raised:
            try:
                label = walker.step()
            except RMError as error:  # a service refusal that escaped a direct call is a bug as well
                pytest.fail(f"seed {seed} step {n}: unhandled {error!r} after {walker.log[-6:]}")
            except sqlite3.IntegrityError:
                continue  # the "other window" tried a raw delete of a row that is still referenced
        walker.log.append(label)
        assert not raised, f"seed {seed} step {n} ({label}): {raised[0][1]!r}\n{walker.log[-6:]}"
        walker.invariants()
    walker.consistent_after_refresh()
    assert walker.dialogs_run >= 3 and writable.conn.total_changes > 100, "the walk did not exercise the page"
