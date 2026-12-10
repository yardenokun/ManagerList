"""Behaviour of the classification page and its editors, driven like a user (clicks, keys, scripted dialogs).

Modal dialogs never open: ``dialogs.confirm/show_error`` are recorders and every editor's ``exec`` is replaced by a
script that fills the real widgets and presses the real buttons. Assertions go through the services.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtWidgets import QApplication, QDialog, QTreeWidgetItem

from helpers_classification import populate
from researchmanager.core import classification as c
from researchmanager.core import store
from researchmanager.core import workspace as ws
from researchmanager.core.constants import STATES
from researchmanager.errors import RMError, ValidationError
from researchmanager.i18n import has_key, t
from researchmanager.ui import dialogs
from researchmanager.ui.editors import classification_editors as ed
from researchmanager.ui.editors.classification_editors import (
    NamedItemDialog,
    ParentChooserDialog,
    StatusLabelDialog,
    SubjectDialog,
)
from researchmanager.ui.pages.classification import TAB_KEYS, ClassificationPage
from researchmanager.ui.widgets import classification_common as common
from researchmanager.ui.widgets.classification_common import ARCHIVED_ROLE, ID_ROLE, KIND_ROLE
from researchmanager.ui.widgets.classification_subjects import child_items
from researchmanager.ui.widgets.swatches import PALETTE
from uicheck import clipped_widgets

BLUE, RED, GREEN = PALETTE[1][0], PALETTE[7][0], PALETTE[3][0]
ALT = Qt.KeyboardModifier.AltModifier


# ------------------------------------------------------------------------------------------------ fixtures


@pytest.fixture(autouse=True)
def ui(monkeypatch):
    """Recorders instead of modal boxes. ``answer`` is what confirm() replies (also to "discard changes?")."""
    rec = SimpleNamespace(confirms=[], errors=[], answer=True)

    def confirm(parent, text, **kwargs):
        rec.confirms.append((text, kwargs))
        return rec.answer

    def show_error(parent, error, **kwargs):
        rec.errors.append(error)

    def forbidden(*args, **kwargs):
        raise AssertionError("unexpected modal box")

    monkeypatch.setattr(dialogs, "confirm", confirm)
    monkeypatch.setattr(dialogs, "show_error", show_error)
    for name in ("info", "warn", "choose"):
        monkeypatch.setattr(dialogs, name, forbidden)
    return rec


@pytest.fixture
def writable(bare_session):
    return bare_session


@pytest.fixture
def page(controller, writable, qtbot):
    widget = ClassificationPage(controller, writable)
    qtbot.addWidget(widget)
    widget.resize(1100, 720)
    widget.show()
    return widget


@pytest.fixture
def ro_page(controller, make_workspace, qtbot):
    """A read-only page over a workspace that has sample data."""
    path = make_workspace(seed=None)
    writer = ws.open_workspace(path, read_only=False, actor="בודק")
    populate(writer)
    writer.close()
    session = ws.open_workspace(path, read_only=True, actor="בודק")
    widget = ClassificationPage(controller, session)
    qtbot.addWidget(widget)
    widget.resize(1100, 720)
    widget.show()
    yield widget
    widget.close()
    session.close()


def script(monkeypatch, dialog_class, steps):
    """Replace ``dialog_class.exec``: run ``steps(dialog)`` on the real dialog, then report how it ended."""
    opened = []

    def fake_exec(self):
        opened.append(self)
        steps(self)
        return int(self.result())

    monkeypatch.setattr(dialog_class, "exec", fake_exec)
    return opened


def fill_and_save(name=None, color=False):
    """A dialog script: type the name, optionally pick a colour swatch, press Save."""

    def steps(dialog):
        if name is not None:
            dialog.name_edit.setText(name)
        if color is not False:
            dialog.color_picker._buttons[color].click()
        dialog.save_button.click()

    return steps


def error_text(rec) -> str:
    return rec.errors[-1].user_message()


# ------------------------------------------------------------------------------------------------ helpers


def table_of(tab):
    return tab.view.table


def names(tab) -> list[str]:
    """Names in the displayed order of a list tab."""
    table = table_of(tab)
    return [table.item(r, 0).text() for r in range(table.rowCount()) if not table.isRowHidden(r)]


def rid(tab, name: str) -> int:
    table = table_of(tab)
    for row_id in table.ids(visible_only=False):
        if table.row_data(row_id)["name"] == name:
            return row_id
    raise AssertionError(f"{name!r} not in {names(tab)}")


def cell(tab, name: str, column: str) -> str:
    return str(table_of(tab).row_data(rid(tab, name))[column])


def walk(tree):
    """Every item of a tree widget, depth first, with its depth."""
    out = []

    def visit(item, depth):
        out.append((depth, item))
        for child in child_items(item):
            visit(child, depth + 1)

    for i in range(tree.topLevelItemCount()):
        visit(tree.topLevelItem(i), 0)
    return out


def shown(tab) -> list[tuple[int, str]]:
    """(depth, name) of the visible subject-tree items."""
    return [(d, i.text(0)) for d, i in walk(tab.tree) if not i.isHidden()]


def subject_item(tab, name: str) -> QTreeWidgetItem:
    return next(i for _d, i in walk(tab.tree) if i.text(0) == name and i.data(0, KIND_ROLE) != "group")


def select_name(tab, name: str) -> int:
    row_id = rid(tab, name)
    assert tab.select_id(row_id)
    return row_id


def select_item(tab, name: str) -> int:
    item = subject_item(tab, name)
    tab.tree.setCurrentItem(item)
    return int(item.data(0, ID_ROLE))


def db_names(rows) -> list[str]:
    return [r["name"] for r in rows]


def enabled(*buttons) -> list[bool]:
    return [b.isEnabled() for b in buttons]


# ------------------------------------------------------------------------------------------------ the page


def test_tabs_are_in_logical_rtl_order_with_hebrew_names(page):
    assert TAB_KEYS == ("category", "subject", "tag", "priority", "status")
    assert [page.tabs.tabText(i) for i in range(page.tabs.count())] == [
        "קטגוריות", "נושאים", "תגיות", "עדיפויות", "תוויות מצב",
    ]
    assert page.tabs.currentIndex() == 0
    first = page.tabs.tabBar().tabRect(0)
    last = page.tabs.tabBar().tabRect(4)
    assert first.center().x() > last.center().x(), "the first tab sits at the right edge"
    assert page.heading.text() == t("nav.classification")


def test_page_reloads_when_shown_again_and_on_refresh(page, writable):
    tab = page.tab("category")
    assert names(tab) == []
    c.create_category(writable, "נוצרה במקום אחר")
    assert names(tab) == []  # nothing is cached or pushed: the page reloads when asked...
    page.hide()
    page.show()  # ...which happens whenever it is shown again (other pages may have changed the data)
    assert names(tab) == ["נוצרה במקום אחר"]
    c.create_category(writable, "עוד אחת")
    page.refresh()
    assert names(tab) == ["נוצרה במקום אחר", "עוד אחת"]


def test_every_dynamic_catalog_key_exists():
    for kind in ("category", "tag", "priority", "subject", "status"):
        for suffix in ("intro", "empty_title", "empty_hint", "table", "archive_confirm", "new_title", "edit_title", "view_title"):
            assert has_key(f"clsui.{kind}.{suffix}"), (kind, suffix)
    for kind in ("category", "tag", "priority", "status"):
        assert has_key(f"clsui.{kind}.add") and has_key(f"clsui.{kind}.add_tip"), kind
    for key in TAB_KEYS:
        assert has_key(f"clsui.tab.{key}")
    for state in STATES:
        assert has_key(f"classification.state.{state}")


def test_page_constructor_matches_the_main_window_contract(controller, writable, qtbot):
    from researchmanager.ui.main_window import PAGES

    factory = next(f for key, _l, _i, f in PAGES if key == "classification")
    assert factory is ClassificationPage
    widget = factory(controller, writable)
    qtbot.addWidget(widget)
    assert widget.objectName() == "page" and widget.session is writable


@pytest.mark.parametrize("filled", [False, True], ids=["empty", "filled"])
@pytest.mark.parametrize("size", [(740, 510), (1146, 678)], ids=["page-minimum", "1366x768"])
def test_no_text_is_clipped_on_any_tab(controller, writable, qtbot, size, filled):
    """Every tab, empty and filled, at the page minimum (960x600 window) and at 1366x768."""
    if filled:
        populate(writable)
    widget = ClassificationPage(controller, writable)
    qtbot.addWidget(widget)
    widget.resize(*size)
    widget.show()
    for key in TAB_KEYS:
        widget.show_tab(key)
        QApplication.processEvents()
        assert clipped_widgets(widget) == [], key


# ------------------------------------------------------------------------------------------------ categories


def test_add_category_through_the_dialog(page, writable, monkeypatch):
    tab = page.tab("category")
    opened = script(monkeypatch, NamedItemDialog, fill_and_save("  מחקר   ופיתוח ", BLUE))
    tab.add_button.click()
    (dialog,) = opened
    assert dialog.windowTitle() == "קטגוריה חדשה" and dialog.saved_id is not None
    assert names(tab) == ["מחקר ופיתוח"]  # whitespace collapsed by the service
    row = c.list_categories(writable.conn)[0]
    assert (row["name"], row["color"]) == ("מחקר ופיתוח", BLUE)
    assert tab.selected_id() == row["id"], "the new row is selected"
    assert cell(tab, "מחקר ופיתוח", "color_name") == "כחול"  # colour is paired with its Hebrew name
    assert not table_of(tab).item(0, 0).icon().isNull(), "and with a chip next to the name"
    assert cell(tab, "מחקר ופיתוח", "usage") == t("clsui.usage.none")
    assert [r["operation"] for r in writable.conn.execute("SELECT operation FROM audit_log WHERE entity_kind='category'")] == [
        "category_created"
    ]


def test_category_without_colour_still_gets_an_aligned_chip_and_a_name(page, writable, monkeypatch):
    c.create_category(writable, "ללא צבע")
    page.refresh()
    tab = page.tab("category")
    assert cell(tab, "ללא צבע", "color_name") == t("color.none")
    assert not table_of(tab).item(0, 0).icon().isNull()  # a dashed outline keeps the names aligned


@pytest.mark.parametrize(
    ("typed", "expected"),
    [
        ("", t("error.required")),
        ("   ", t("error.required")),
        ("‏‎", t("error.required")),  # only invisible marks: the service says it is empty
        ("ת" * 121, t("error.too_long", limit=c.NAME_MAX)),
        ("שם\x00עם בקרה", t("error.invalid_value")),
    ],
)
def test_category_validation_errors_are_shown_inline_and_nothing_is_saved(page, writable, monkeypatch, typed, expected):
    tab = page.tab("category")
    seen = []

    def steps(dialog):
        dialog.name_edit.setText(typed)
        dialog.save_button.click()
        seen.append((dialog.error_label.text(), not dialog.error_label.isHidden(), dialog.result()))

    script(monkeypatch, NamedItemDialog, steps)
    tab.add_button.click()
    assert seen == [(expected, True, QDialog.DialogCode.Rejected)]
    assert c.list_categories(writable.conn, True) == [] and names(tab) == []


def test_duplicate_category_name_is_refused_inline_even_with_niqqud_and_final_letters(page, writable, monkeypatch):
    c.create_category(writable, "מלך")
    page.refresh()
    seen = []

    def steps(dialog):
        dialog.name_edit.setText("מֶלֶכ")  # niqqud, and a final letter written in its regular form
        dialog.save_button.click()
        seen.append(dialog.error_label.text())

    script(monkeypatch, NamedItemDialog, steps)
    page.tab("category").add_button.click()
    assert seen == [t("error.duplicate_name")]
    assert db_names(c.list_categories(writable.conn)) == ["מלך"]


def test_edit_category_by_double_click_and_by_enter_renames_and_recolours(page, writable, monkeypatch, qtbot):
    first = c.create_category(writable, "רכש", color=RED)
    c.create_category(writable, "הכשרות")
    page.refresh()
    tab = page.tab("category")
    table = table_of(tab)
    select_name(tab, "הכשרות")
    opened = script(monkeypatch, NamedItemDialog, fill_and_save("הכשרות ופיתוח", GREEN))
    table.itemDoubleClicked.emit(table.item(table.row_of(rid(tab, "הכשרות")), 0))
    assert opened[-1].windowTitle() == "עריכת קטגוריה"
    assert names(tab) == ["רכש", "הכשרות ופיתוח"] and tab.selected_id() == rid(tab, "הכשרות ופיתוח")
    assert cell(tab, "הכשרות ופיתוח", "color_name") == "ירוק"

    select_name(tab, "רכש")
    opened = script(monkeypatch, NamedItemDialog, fill_and_save("רכש וחוזים"))
    qtbot.keyClick(table, Qt.Key.Key_Return)  # Enter edits the current row
    assert len(opened) == 1 and c.get_category(writable.conn, first)["name"] == "רכש וחוזים"
    assert c.get_category(writable.conn, first)["color"] == RED, "the colour was not touched"


def test_renaming_to_an_existing_name_is_refused_inline(page, writable, monkeypatch):
    c.create_category(writable, "רכש")
    b = c.create_category(writable, "תפעול")
    page.refresh()
    tab = page.tab("category")
    select_name(tab, "תפעול")
    seen = []

    def steps(dialog):
        dialog.name_edit.setText("רכש")
        dialog.save_button.click()
        seen.append(dialog.error_label.text())

    script(monkeypatch, NamedItemDialog, steps)
    tab.edit_button.click()
    assert seen == [t("error.duplicate_name")] and c.get_category(writable.conn, b)["name"] == "תפעול"


def test_archive_and_restore_a_category_with_a_confirmation(page, writable, ui):
    a = c.create_category(writable, "רכש")
    c.create_category(writable, "תפעול")
    page.refresh()
    tab = page.tab("category")
    select_name(tab, "רכש")
    assert tab.archive_button.text() == "העברה לארכיון"

    ui.answer = False
    tab.archive_button.click()
    assert c.get_category(writable.conn, a)["archived_at"] is None and len(ui.confirms) == 1
    text, kwargs = ui.confirms[0]
    assert "רכש" in text and "ימשיכו להציג" in text and "לשחזר" in text, "explains that records keep the value"
    assert t("clsui.usage.none") in text and kwargs["yes"] == "העברה לארכיון"

    ui.answer = True
    tab.archive_button.click()
    assert c.get_category(writable.conn, a)["archived_at"] is not None
    assert names(tab) == ["תפעול"], "archived rows are hidden by default"

    tab.show_archived.setChecked(True)
    assert names(tab) == ["תפעול", "רכש"], "archived rows come last"
    assert cell(tab, "רכש", "state") == "בארכיון" and cell(tab, "תפעול", "state") == "פעיל"
    select_name(tab, "רכש")
    assert tab.archive_button.text() == "שחזור"
    tab.archive_button.click()
    assert len(ui.confirms) == 2, "restoring needs no confirmation"
    assert c.get_category(writable.conn, a)["archived_at"] is None
    assert names(tab) == ["רכש", "תפעול"], "restored at its remembered place"
    assert tab.selected_id() == a, "selection survives every refresh"


def test_delete_key_archives_after_confirmation_and_does_nothing_on_archived_rows(page, writable, ui, qtbot):
    a = c.create_category(writable, "רכש")
    page.refresh()
    tab = page.tab("category")
    select_name(tab, "רכש")
    ui.answer = False
    qtbot.keyClick(table_of(tab), Qt.Key.Key_Delete)
    assert len(ui.confirms) == 1 and c.get_category(writable.conn, a)["archived_at"] is None
    ui.answer = True
    qtbot.keyClick(table_of(tab), Qt.Key.Key_Delete)
    assert c.get_category(writable.conn, a)["archived_at"] is not None
    tab.show_archived.setChecked(True)
    select_name(tab, "רכש")
    qtbot.keyClick(table_of(tab), Qt.Key.Key_Delete)
    assert len(ui.confirms) == 2, "Delete on an archived row asks nothing and changes nothing"


def test_restore_is_refused_when_the_name_was_taken_meanwhile(page, writable, ui):
    old = c.create_category(writable, "רכש")
    c.archive_category(writable, old)
    c.create_category(writable, "רכש")
    page.refresh()
    tab = page.tab("category")
    tab.show_archived.setChecked(True)
    assert names(tab) == ["רכש", "רכש"] and tab.select_id(old)
    tab.archive_button.click()  # now "restore"
    assert error_text(ui) == t("error.duplicate_name")
    assert c.get_category(writable.conn, old)["archived_at"] is not None and tab.selected_id() == old


def test_an_archived_category_can_be_renamed_to_clear_a_clash_and_then_restored(page, writable, ui, monkeypatch):
    old = c.create_category(writable, "רכש")
    c.archive_category(writable, old)
    c.create_category(writable, "רכש")
    page.refresh()
    tab = page.tab("category")
    tab.show_archived.setChecked(True)
    assert tab.select_id(old)
    script(monkeypatch, NamedItemDialog, fill_and_save("רכש ישן"))
    tab.edit_button.click()
    assert c.get_category(writable.conn, old)["name"] == "רכש ישן"
    tab.archive_button.click()  # restore
    assert ui.errors == [] and c.get_category(writable.conn, old)["archived_at"] is None
    assert sorted(names(tab)) == sorted(["רכש", "רכש ישן"])


def test_selection_survives_a_refresh_while_a_search_is_active(page, writable):
    for name in ("א-ראשון", "ב-שני", "א-שלישי"):
        c.create_category(writable, name)
    page.refresh()
    tab = page.tab("category")
    tab.search.setText("א-")
    tab.search.flush()
    chosen = select_name(tab, "א-שלישי")
    c.create_category(writable, "א-רביעי")
    page.refresh()
    assert tab.selected_id() == chosen and names(tab) == ["א-ראשון", "א-שלישי", "א-רביעי"]


def test_category_order_buttons_and_alt_arrows_call_the_service(page, writable, qtbot):
    ids = [c.create_category(writable, name) for name in ("א", "ב", "ג")]
    page.refresh()
    tab = page.tab("category")
    select_name(tab, "ב")
    assert enabled(tab.move_up_button, tab.move_down_button) == [True, True]
    tab.move_up_button.click()
    assert db_names(c.list_categories(writable.conn)) == ["ב", "א", "ג"] and names(tab) == ["ב", "א", "ג"]
    assert tab.selected_id() == ids[1], "the moved row stays selected"
    assert enabled(tab.move_up_button, tab.move_down_button) == [False, True], "no neighbour above the first row"
    qtbot.keyClick(table_of(tab), Qt.Key.Key_Down, ALT)
    qtbot.keyClick(table_of(tab), Qt.Key.Key_Down, ALT)
    assert db_names(c.list_categories(writable.conn)) == ["א", "ג", "ב"]
    assert enabled(tab.move_up_button, tab.move_down_button) == [True, False]
    qtbot.keyClick(table_of(tab), Qt.Key.Key_Down, ALT)  # past the end: nothing happens, no error
    assert db_names(c.list_categories(writable.conn)) == ["א", "ג", "ב"]
    qtbot.keyClick(table_of(tab), Qt.Key.Key_Up, ALT)
    assert db_names(c.list_categories(writable.conn)) == ["א", "ב", "ג"]


def test_archived_rows_cannot_be_moved(page, writable):
    c.create_category(writable, "א")
    b = c.create_category(writable, "ב")
    c.archive_category(writable, b)
    page.refresh()
    tab = page.tab("category")
    tab.show_archived.setChecked(True)
    tab.select_id(b)
    assert enabled(tab.move_up_button, tab.move_down_button) == [False, False]


def test_search_ignores_niqqud_and_final_letters_and_shows_no_results(page, writable, qtbot):
    for name in ("שָׁלוֹם עולם", "מלך הסרטים", "רכש"):
        c.create_category(writable, name)
    page.refresh()
    tab = page.tab("category")
    tab.search.setText("שלום")
    tab.search.flush()
    assert names(tab) == ["שָׁלוֹם עולם"]
    tab.search.setText("מלכ")  # a final letter typed as a regular one
    tab.search.flush()
    assert names(tab) == ["מלך הסרטים"]
    tab.search.setText("אין כזה")
    tab.search.flush()
    assert tab.view.showing_no_results()
    tab.view.empty.action_button.click()  # "clear search"
    assert tab.search.text() == "" and tab.view.table.visible_count() == 3 and not tab.view.showing_placeholder()


def test_empty_state_offers_the_add_action(page, writable, monkeypatch):
    tab = page.tab("category")
    assert tab.view.showing_placeholder() and tab.view.empty.title_label.text() == "עדיין לא הוגדרו קטגוריות"
    assert tab.view.empty.action_button.text() == "קטגוריה חדשה"
    assert tab.move_strip is not None and not tab.move_strip.isVisible(), "nothing to reorder yet"
    script(monkeypatch, NamedItemDialog, fill_and_save("ראשונה"))
    tab.view.empty.action_button.click()
    assert names(tab) == ["ראשונה"] and not tab.view.showing_placeholder() and tab.move_strip.isVisible()


def test_context_menu_entries_and_actions(page, writable, monkeypatch, ui):
    a = c.create_category(writable, "א")
    c.create_category(writable, "ב")
    page.refresh()
    tab = page.tab("category")
    menus = []
    monkeypatch.setattr(common, "popup_menu", lambda parent, pos, entries: menus.append(entries))
    table = table_of(tab)
    rect = table.visualItemRect(table.item(table.row_of(a), 0))
    table.customContextMenuRequested.emit(rect.center())
    assert tab.selected_id() == a, "the right-clicked row becomes the selection"
    labels = [e[0] for e in menus[-1] if e is not None]
    assert labels == ["עריכה", "הזזה למעלה", "הזזה למטה", "העברה לארכיון"]
    states = {e[0]: e[2] for e in menus[-1] if e is not None}
    assert states["הזזה למעלה"] is False and states["הזזה למטה"] is True
    table.customContextMenuRequested.emit(QPoint(2, table.viewport().height() - 2))  # blank area
    assert [(e[0], e[2]) for e in menus[-1]] == [("קטגוריה חדשה", True)]
    down = next(e for e in tab.menu_entries(a) if e is not None and e[0] == "הזזה למטה")
    down[1]()
    assert db_names(c.list_categories(writable.conn)) == ["ב", "א"]
    archive = next(e for e in tab.menu_entries(a) if e is not None and e[0] == "העברה לארכיון")
    archive[1]()
    assert c.get_category(writable.conn, a)["archived_at"] is not None and len(ui.confirms) == 1
    tab.show_archived.setChecked(True)
    labels = [e[0] for e in tab.menu_entries(a) if e is not None]
    assert labels == ["עריכה", "שחזור"], "an archived row can be edited (to resolve a name clash) or restored"


def test_usage_counts_are_real_and_shown_in_the_table_and_the_confirmation(page, writable, ui):
    rnd = c.create_category(writable, "מחקר ופיתוח")
    buy = c.create_category(writable, "רכש")
    project = store.insert(
        writable, "project", {"name": "פרויקט", "name_norm": "פרויקט", "category_id": rnd}, kind="project"
    )
    for i in range(3):
        store.insert(
            writable, "task",
            {"title": f"משימה {i}", "title_norm": f"משימה {i}", "project_id": project, "category_id": buy},
            kind="task",
        )
    page.refresh()
    tab = page.tab("category")
    assert cell(tab, "רכש", "usage") == "משימות: 3" and cell(tab, "מחקר ופיתוח", "usage") == "פרויקטים: 1"
    select_name(tab, "רכש")
    tab.archive_button.click()
    assert "משימות: 3" in ui.confirms[-1][0]
    # independence: the purchasing task inside the R&D project keeps its own category, whatever happens to either
    cats = {r["id"]: r["category_id"] for r in writable.conn.execute("SELECT id, category_id FROM task")}
    assert set(cats.values()) == {buy}
    assert writable.conn.execute("SELECT category_id FROM project").fetchone()[0] == rnd


def test_a_vanished_row_is_reported_and_the_list_reloaded(page, writable, ui, monkeypatch):
    a = c.create_category(writable, "נעלמת")
    c.create_category(writable, "נשארת")
    page.refresh()
    tab = page.tab("category")
    select_name(tab, "נעלמת")
    writable.conn.execute("DELETE FROM category WHERE id = ?", (a,))  # removed behind the page's back
    tab.archive_button.click()
    assert error_text(ui) == t("error.entity_not_found") and names(tab) == ["נשארת"]
    b = rid(tab, "נשארת")
    writable.conn.execute("DELETE FROM category WHERE id = ?", (b,))
    tab.edit(b)  # opening the editor of a stale row
    assert error_text(ui) == t("error.entity_not_found") and names(tab) == []


def test_read_only_session_disables_every_mutation_but_allows_viewing(ro_page, ui, monkeypatch, qtbot):
    tab = ro_page.tab("category")
    tooltip = t("widgets.read_only_tooltip")
    assert enabled(tab.add_button, tab.edit_button, tab.archive_button, tab.move_up_button, tab.move_down_button) == [False] * 5
    assert tab.add_button.toolTip() == tooltip and tab.move_up_button.toolTip() == tooltip
    assert tab.search.isEnabled() and tab.show_archived.isEnabled(), "searching and filtering stay available"
    before = [dict(r) for r in ro_page.session.conn.execute("SELECT * FROM category")]
    first = tab.view.table.ids()[0]
    tab.select_id(first)
    assert enabled(tab.edit_button, tab.archive_button, tab.move_down_button) == [False, False, False]
    qtbot.keyClick(table_of(tab), Qt.Key.Key_Delete)
    qtbot.keyClick(table_of(tab), Qt.Key.Key_Down, ALT)
    assert ui.confirms == [] and ui.errors == []
    entries = tab.menu_entries(first)
    assert [e[2] for e in entries if e is not None] == [True, False, False, False], "only 'show details' is live"
    assert entries[0][0] == t("clsui.view")
    seen = []

    def view(dialog):
        seen.append((dialog.read_only, dialog.name_edit.isEnabled(), dialog.color_picker.isEnabled(), dialog.save_button))
        dialog.reject()

    script(monkeypatch, NamedItemDialog, view)
    qtbot.keyClick(table_of(tab), Qt.Key.Key_Return)  # Enter shows the details read-only
    assert seen == [(True, False, False, None)]
    assert [dict(r) for r in ro_page.session.conn.execute("SELECT * FROM category")] == before
    for key in ("subject", "tag", "priority", "status"):
        other = ro_page.tab(key)
        assert other.read_only
        buttons = [other.actions.itemAt(i).widget() for i in range(other.actions.count()) if other.actions.itemAt(i).widget()]
        assert buttons and not any(b.isEnabled() for b in buttons), key


# ------------------------------------------------------------------------------------------------ priorities


def ranks(tab) -> dict[str, object]:
    return {n: cell(tab, n, "rank") for n in names(tab)}


def test_priorities_show_their_rank_and_move_with_buttons_and_alt_arrows(page, writable, qtbot):
    ids = {n: c.create_priority(writable, n, color=col) for n, col in (("דחופה", RED), ("גבוהה", None), ("נמוכה", None))}
    page.refresh()
    tab = page.show_tab("priority")
    assert names(tab) == ["דחופה", "גבוהה", "נמוכה"]
    assert ranks(tab) == {"דחופה": "1", "גבוהה": "2", "נמוכה": "3"}
    assert tab.view.table.horizontalHeaderItem(1).text() == "דירוג"
    select_name(tab, "נמוכה")
    tab.move_up_button.click()
    assert db_names(c.list_priorities(writable.conn)) == ["דחופה", "נמוכה", "גבוהה"]
    assert ranks(tab) == {"דחופה": "1", "נמוכה": "2", "גבוהה": "3"} and tab.selected_id() == ids["נמוכה"]
    qtbot.keyClick(table_of(tab), Qt.Key.Key_Up, ALT)
    assert db_names(c.list_priorities(writable.conn)) == ["נמוכה", "דחופה", "גבוהה"]
    assert enabled(tab.move_up_button, tab.move_down_button) == [False, True]
    qtbot.keyClick(table_of(tab), Qt.Key.Key_Up, ALT)  # already first
    assert db_names(c.list_priorities(writable.conn)) == ["נמוכה", "דחופה", "גבוהה"]


def test_archiving_a_priority_closes_the_gap_and_restoring_returns_it_to_its_rank(page, writable, ui):
    for n in ("דחופה", "גבוהה", "נמוכה"):
        c.create_priority(writable, n)
    page.refresh()
    tab = page.show_tab("priority")
    select_name(tab, "גבוהה")
    tab.archive_button.click()
    assert "הדירוג של שאר העדיפויות יתעדכן" in ui.confirms[-1][0]
    assert ranks(tab) == {"דחופה": "1", "נמוכה": "2"}
    tab.show_archived.setChecked(True)
    assert names(tab) == ["דחופה", "נמוכה", "גבוהה"] and cell(tab, "גבוהה", "rank") == "None"
    select_name(tab, "גבוהה")
    tab.archive_button.click()
    assert ranks(tab) == {"דחופה": "1", "גבוהה": "2", "נמוכה": "3"}


def test_add_priority_appends_at_the_end_and_rejects_duplicates(page, writable, monkeypatch):
    c.create_priority(writable, "גבוהה")
    page.refresh()
    tab = page.show_tab("priority")
    script(monkeypatch, NamedItemDialog, fill_and_save("נמוכה", RED))
    tab.add_button.click()
    assert names(tab) == ["גבוהה", "נמוכה"] and cell(tab, "נמוכה", "rank") == "2"
    seen = []

    def steps(dialog):
        dialog.name_edit.setText("גבוהה")
        dialog.save_button.click()
        seen.append(dialog.error_label.text())

    script(monkeypatch, NamedItemDialog, steps)
    tab.add_button.click()
    assert seen == [t("error.duplicate_name")]


# ------------------------------------------------------------------------------------------------ tags


def test_tags_are_alphabetical_sortable_and_searchable(page, writable, monkeypatch):
    for name in ("ממתין לאישור", "דחוף ללקוח", "אבטחת איכות"):
        c.create_tag(writable, name)
    page.refresh()
    tab = page.show_tab("tag")
    assert names(tab) == db_names(c.list_tags(writable.conn)), "the service order is shown"
    assert tab.move_up_button is None and tab.move_strip is None, "tags have no manual order"
    assert table_of(tab).horizontalHeader().sectionsClickable()
    table_of(tab).sortItems(0, Qt.SortOrder.AscendingOrder)
    ascending = names(tab)
    table_of(tab).sortItems(0, Qt.SortOrder.DescendingOrder)
    assert names(tab) == list(reversed(ascending)) and sorted(ascending) == sorted(names(tab))
    for key in ("category", "priority"):
        assert not page.tab(key).view.table.horizontalHeader().sectionsClickable(), "manual order is not sortable away"
    tab.search.setText("לקוח")
    tab.search.flush()
    assert names(tab) == ["דחוף ללקוח"]


def test_tag_lifecycle_through_the_ui(page, writable, monkeypatch, ui):
    tab = page.show_tab("tag")
    script(monkeypatch, NamedItemDialog, fill_and_save("דחוף", RED))
    tab.add_button.click()
    assert tab.view.empty.title_label.text() == "עדיין לא הוגדרו תגיות" or names(tab) == ["דחוף"]
    tag = rid(tab, "דחוף")
    assert c.get_tag(writable.conn, tag)["color"] == RED
    select_name(tab, "דחוף")
    tab.archive_button.click()
    assert "לתייג" in ui.confirms[-1][0] and c.get_tag(writable.conn, tag)["archived_at"] is not None
    assert tab.view.showing_placeholder(), "no active tags left"
    tab.show_archived.setChecked(True)
    select_name(tab, "דחוף")
    tab.archive_button.click()
    assert c.get_tag(writable.conn, tag)["archived_at"] is None and names(tab) == ["דחוף"]


# ------------------------------------------------------------------------------------------------ subjects


def make_tree(session):
    """כימיה > (סינתזה, אנליטית), ציוד > מכשור; returns {name: id}."""
    ids = {"כימיה": c.create_subject(session, "כימיה"), "ציוד": c.create_subject(session, "ציוד")}
    ids["סינתזה"] = c.create_subject(session, "סינתזה", parent_id=ids["כימיה"])
    ids["אנליטית"] = c.create_subject(session, "אנליטית", parent_id=ids["כימיה"])
    ids["מכשור"] = c.create_subject(session, "מכשור", parent_id=ids["ציוד"])
    return ids


def test_subject_tree_shows_nesting_and_usage(page, writable):
    make_tree(writable)
    page.refresh()
    tab = page.show_tab("subject")
    assert shown(tab) == [(0, "כימיה"), (1, "סינתזה"), (1, "אנליטית"), (0, "ציוד"), (1, "מכשור")]
    assert subject_item(tab, "סינתזה").text(1) == t("clsui.usage.none")
    assert [tab.tree.headerItem().text(i) for i in range(3)] == ["נושא", "שימוש", "מצב"]
    assert subject_item(tab, "כימיה").isExpanded(), "new branches start expanded"


def test_add_root_and_child_subjects_select_and_reveal_the_new_one(page, writable, monkeypatch):
    ids = make_tree(writable)
    page.refresh()
    tab = page.show_tab("subject")
    tab.tree.collapseItem(subject_item(tab, "כימיה"))
    select_item(tab, "כימיה")
    opened = script(monkeypatch, SubjectDialog, fill_and_save("פולימרים"))
    tab.add_child_button.click()
    assert opened[-1].parent_id == ids["כימיה"] and opened[-1].windowTitle() == "נושא חדש"
    assert (1, "פולימרים") in shown(tab)
    assert subject_item(tab, "כימיה").isExpanded(), "the parent opens so the new child is visible"
    assert tab.selected_id() == c.subject_tree(writable.conn)[0].children[-1].id
    select_item(tab, "ציוד")
    script(monkeypatch, SubjectDialog, fill_and_save("הכשרות"))
    tab.add_root_button.click()
    roots = [n.name for n in c.subject_tree(writable.conn)]
    assert roots == ["כימיה", "ציוד", "הכשרות"], "a root is added after the other roots whatever is selected"
    assert tab.current_item().parent() is None, "and the new root is the selection"


def test_duplicate_subject_names_are_only_refused_among_siblings(page, writable, monkeypatch):
    ids = make_tree(writable)
    page.refresh()
    tab = page.show_tab("subject")
    seen = []

    def steps(dialog):
        dialog.name_edit.setText("סינתזה")
        dialog.save_button.click()
        seen.append(dialog.error_label.text())

    select_item(tab, "כימיה")
    script(monkeypatch, SubjectDialog, steps)
    tab.add_child_button.click()
    assert seen == [t("error.duplicate_name")]
    select_item(tab, "ציוד")  # the same name under another parent is fine
    script(monkeypatch, SubjectDialog, fill_and_save("סינתזה"))
    tab.add_child_button.click()
    assert [n.name for n in c.subject_tree(writable.conn)[1].children] == ["מכשור", "סינתזה"]
    assert ids["סינתזה"] != c.subject_tree(writable.conn)[1].children[1].id


def test_edit_subject_renames_through_enter_and_double_click(page, writable, monkeypatch, qtbot):
    ids = make_tree(writable)
    page.refresh()
    tab = page.show_tab("subject")
    select_item(tab, "מכשור")
    opened = script(monkeypatch, SubjectDialog, fill_and_save("מכשור מדידה"))
    qtbot.keyClick(tab.tree, Qt.Key.Key_Return)
    assert opened[-1].windowTitle() == "עריכת נושא" and c.get_subject(writable.conn, ids["מכשור"])["name"] == "מכשור מדידה"
    assert tab.selected_id() == ids["מכשור"]
    script(monkeypatch, SubjectDialog, fill_and_save("מכשור וציוד"))
    tab.tree.itemActivated.emit(subject_item(tab, "מכשור מדידה"), 0)
    assert c.get_subject(writable.conn, ids["מכשור"])["name"] == "מכשור וציוד"


def test_expand_state_and_selection_survive_a_refresh(page, writable):
    ids = make_tree(writable)
    page.refresh()
    tab = page.show_tab("subject")
    tab.tree.collapseItem(subject_item(tab, "כימיה"))
    select_item(tab, "ציוד")
    c.create_subject(writable, "נוסף")  # another page / process changes the data
    page.refresh()
    assert not subject_item(tab, "כימיה").isExpanded() and subject_item(tab, "ציוד").isExpanded()
    assert tab.selected_id() == ids["ציוד"]
    tab.tree.expandItem(subject_item(tab, "כימיה"))
    page.refresh()
    assert subject_item(tab, "כימיה").isExpanded()


def test_move_a_subject_through_the_parent_chooser(page, writable, monkeypatch):
    ids = make_tree(writable)
    page.refresh()
    tab = page.show_tab("subject")
    select_item(tab, "מכשור")
    seen = []

    def choose(dialog):
        seen.append((dialog.chosen_parent_id(), dialog.windowTitle()))
        dialog._by_id[ids["כימיה"]].treeWidget().setCurrentItem(dialog._by_id[ids["כימיה"]])
        dialog.save_button.click()

    script(monkeypatch, ParentChooserDialog, choose)
    tab.move_button.click()
    assert seen == [(ids["ציוד"], "בחירת נושא אב")], "the current parent is preselected"
    assert c.get_subject(writable.conn, ids["מכשור"])["parent_id"] == ids["כימיה"]
    assert (1, "מכשור") in shown(tab) and tab.selected_id() == ids["מכשור"]
    script(monkeypatch, ParentChooserDialog, lambda d: (d.tree.setCurrentItem(d._by_id[None]), d.save_button.click()))
    tab.move_button.click()  # to the top level
    assert c.get_subject(writable.conn, ids["מכשור"])["parent_id"] is None


def test_parent_chooser_shows_the_services_refusals_inline(page, writable, monkeypatch):
    ids = make_tree(writable)
    deep = ids["אנליטית"]
    for depth in range(c.MAX_SUBJECT_DEPTH - 2):  # כימיה > אנליטית > ... down to the depth limit
        deep = c.create_subject(writable, f"רמה {depth}", parent_id=deep)
    page.refresh()
    tab = page.show_tab("subject")
    results = {}

    def attempt(label, target):
        def steps(dialog):
            dialog.tree.setCurrentItem(dialog._by_id[target])
            dialog.save_button.click()
            results[label] = dialog.error_label.text()
        return steps

    select_item(tab, "כימיה")
    script(monkeypatch, ParentChooserDialog, attempt("cycle", deep))  # under its own descendant
    tab.move_button.click()
    select_item(tab, "ציוד")
    script(monkeypatch, ParentChooserDialog, attempt("deep", deep))  # ציוד > מכשור would exceed the depth limit
    tab.move_button.click()
    select_item(tab, "סינתזה")
    script(monkeypatch, ParentChooserDialog, attempt("self", ids["סינתזה"]))
    tab.move_button.click()
    c.create_subject(writable, "סינתזה", parent_id=ids["ציוד"])
    page.refresh()
    assert tab.select_id(ids["סינתזה"])
    script(monkeypatch, ParentChooserDialog, attempt("dup", ids["ציוד"]))
    tab.move_button.click()
    assert results == {
        "cycle": t("error.cycle"),
        "deep": t("error.subject_too_deep", limit=c.MAX_SUBJECT_DEPTH),
        "self": t("error.cycle"),
        "dup": t("error.duplicate_name"),
    }
    assert c.get_subject(writable.conn, ids["כימיה"])["parent_id"] is None, "nothing was moved by a refused attempt"


def test_parent_chooser_greys_out_the_subject_and_its_subtree_and_marks_the_root_option(writable):
    ids = make_tree(writable)
    dialog = ParentChooserDialog(writable, subject_id=ids["כימיה"], current_parent_id=None)
    forbidden = {sid for sid, item in dialog._by_id.items() if item.data(0, ed.FORBIDDEN_ROLE)}
    assert forbidden == {ids["כימיה"], ids["סינתזה"], ids["אנליטית"]}
    assert dialog._by_id[ids["כימיה"]].toolTip(0) == t("clsui.subject.forbidden_tip")
    assert dialog.chosen_parent_id() is None and dialog._by_id[None].text(0) == "ללא נושא אב (נושא ראשי)"


def test_parent_chooser_without_commit_only_reports_the_choice(writable):
    ids = make_tree(writable)
    dialog = ParentChooserDialog(writable, subject_id=ids["מכשור"], current_parent_id=ids["ציוד"], commit=False)
    dialog.tree.setCurrentItem(dialog._by_id[ids["כימיה"]])
    dialog.accept()
    assert dialog.chosen_parent_id() == ids["כימיה"] and not dialog.moved
    assert c.get_subject(writable.conn, ids["מכשור"])["parent_id"] == ids["ציוד"], "the caller's own save moves it"


def test_subject_dialog_rename_and_move_are_one_transaction(writable, monkeypatch):
    ids = make_tree(writable)
    dialog = SubjectDialog(writable, subject_id=ids["כימיה"])
    dialog.name_edit.setText("כימיה כללית")
    dialog.parent_id = ids["סינתזה"]  # as if chosen in the chooser: under its own child -> cycle
    dialog.save_button.click()
    assert dialog.error_label.text() == t("error.cycle") and not dialog.error_label.isHidden()
    assert c.get_subject(writable.conn, ids["כימיה"])["name"] == "כימיה", "the rename was undone with the refused move"
    dialog.parent_id = ids["ציוד"]
    dialog.save_button.click()
    row = c.get_subject(writable.conn, ids["כימיה"])
    assert (row["name"], row["parent_id"]) == ("כימיה כללית", ids["ציוד"]) and dialog.saved_id == ids["כימיה"]
    assert dialog.result() == QDialog.DialogCode.Accepted


def test_subject_dialog_parent_row_uses_the_chooser(writable, monkeypatch):
    ids = make_tree(writable)
    dialog = SubjectDialog(writable, parent_id=ids["כימיה"])
    assert dialog.parent_label.text() == "כימיה" and not dialog.is_dirty()

    def pick(chooser):
        chooser.tree.setCurrentItem(chooser._by_id[ids["סינתזה"]])
        chooser.accept()

    script(monkeypatch, ParentChooserDialog, pick)
    dialog.choose_button.click()
    assert dialog.parent_id == ids["סינתזה"] and dialog.is_dirty()
    assert dialog.parent_label.text() == c.PATH_SEPARATOR.join(["כימיה", "סינתזה"])
    dialog.name_edit.setText("זרזים")
    dialog.save_button.click()
    assert c.get_subject(writable.conn, dialog.saved_id)["parent_id"] == ids["סינתזה"]


def test_archive_subject_explains_the_subtree_and_restore_needs_a_live_parent(page, writable, ui):
    ids = make_tree(writable)
    page.refresh()
    tab = page.show_tab("subject")
    select_item(tab, "כימיה")
    ui.answer = False
    tab.archive_button.click()
    text = ui.confirms[-1][0]
    assert "כימיה" in text and "ימשיכו להציג" in text and "(מספר: 2)" in text, "two active sub-subjects go along"
    assert c.get_subject(writable.conn, ids["כימיה"])["archived_at"] is None
    ui.answer = True
    tab.archive_button.click()
    assert [n for _d, n in shown(tab)] == ["ציוד", "מכשור"]
    assert all(c.get_subject(writable.conn, ids[n])["archived_at"] for n in ("כימיה", "סינתזה", "אנליטית"))

    tab.show_archived.setChecked(True)
    assert (1, "סינתזה") in shown(tab) and subject_item(tab, "סינתזה").data(0, ARCHIVED_ROLE)
    assert subject_item(tab, "סינתזה").text(2) == "בארכיון" and subject_item(tab, "ציוד").text(2) == "פעיל"
    select_item(tab, "סינתזה")
    assert tab.archive_button.text() == "שחזור" and not tab.add_child_button.isEnabled() and not tab.move_button.isEnabled()
    tab.archive_button.click()
    assert error_text(ui) == t("error.archived_ref"), "the parent is archived: the service refuses"
    assert c.get_subject(writable.conn, ids["סינתזה"])["archived_at"] is not None
    select_item(tab, "כימיה")
    tab.archive_button.click()  # restores only the subject itself
    assert c.get_subject(writable.conn, ids["כימיה"])["archived_at"] is None
    assert c.get_subject(writable.conn, ids["סינתזה"])["archived_at"] is not None
    select_item(tab, "סינתזה")
    tab.archive_button.click()
    assert c.get_subject(writable.conn, ids["סינתזה"])["archived_at"] is None


def test_subject_delete_key_archives(page, writable, ui, qtbot):
    ids = make_tree(writable)
    page.refresh()
    tab = page.show_tab("subject")
    select_item(tab, "מכשור")
    qtbot.keyClick(tab.tree, Qt.Key.Key_Delete)
    assert len(ui.confirms) == 1 and "(מספר:" not in ui.confirms[0][0], "a leaf has no sub-subjects to announce"
    assert c.get_subject(writable.conn, ids["מכשור"])["archived_at"] is not None


def test_subject_order_among_siblings_with_buttons_and_alt_arrows(page, writable, qtbot):
    ids = make_tree(writable)
    page.refresh()
    tab = page.show_tab("subject")
    select_item(tab, "אנליטית")
    assert enabled(tab.move_up_button, tab.move_down_button) == [True, False]
    tab.move_up_button.click()
    assert [n.name for n in c.subject_tree(writable.conn)[0].children] == ["אנליטית", "סינתזה"]
    assert tab.selected_id() == ids["אנליטית"] and enabled(tab.move_up_button, tab.move_down_button) == [False, True]
    qtbot.keyClick(tab.tree, Qt.Key.Key_Down, ALT)
    assert [n.name for n in c.subject_tree(writable.conn)[0].children] == ["סינתזה", "אנליטית"]
    select_item(tab, "ציוד")  # roots move among roots only
    assert enabled(tab.move_up_button, tab.move_down_button) == [True, False]
    qtbot.keyClick(tab.tree, Qt.Key.Key_Up, ALT)
    assert [n.name for n in c.subject_tree(writable.conn)] == ["ציוד", "כימיה"]


def test_subject_search_shows_matches_with_their_ancestors_and_restores_the_expansion(page, writable):
    make_tree(writable)
    page.refresh()
    tab = page.show_tab("subject")
    tab.tree.collapseItem(subject_item(tab, "כימיה"))
    tab.search.setText("סינתזה")
    tab.search.flush()
    assert shown(tab) == [(0, "כימיה"), (1, "סינתזה")], "the ancestor stays, the other branches go"
    assert subject_item(tab, "כימיה").isExpanded(), "a collapsed ancestor is opened to reveal the match"
    tab.search.setText("מכשור")
    tab.search.flush()
    assert shown(tab) == [(0, "ציוד"), (1, "מכשור")]
    tab.search.setText("אין כזה")
    tab.search.flush()
    assert tab.showing_no_results()
    tab.empty.action_button.click()
    assert tab.search.text() == "" and not tab.showing_placeholder()
    assert len(shown(tab)) == 5 and not subject_item(tab, "כימיה").isExpanded(), "the user's collapse is back"


def test_subject_search_ignores_niqqud_and_final_letters(page, writable):
    c.create_subject(writable, "שָׁלוֹם")
    c.create_subject(writable, "מלך")
    page.refresh()
    tab = page.show_tab("subject")
    tab.search.setText("שלום")
    tab.search.flush()
    assert shown(tab) == [(0, "שָׁלוֹם")]
    tab.search.setText("מלכ")
    tab.search.flush()
    assert shown(tab) == [(0, "מלך")]


def test_subject_empty_state_and_context_menu(page, writable, monkeypatch, ui):
    tab = page.show_tab("subject")
    assert tab.showing_placeholder() and tab.empty.action_button.text() == "נושא ראשי חדש"
    assert tab.move_strip is not None and not tab.move_strip.isVisible()
    script(monkeypatch, SubjectDialog, fill_and_save("כימיה"))
    tab.empty.action_button.click()
    assert shown(tab) == [(0, "כימיה")] and not tab.showing_placeholder()
    item = subject_item(tab, "כימיה")
    labels = [e[0] for e in tab.menu_entries(item) if e is not None]
    assert labels == ["עריכה", "תת-נושא חדש", "העברה לנושא אחר", "הזזה למעלה", "הזזה למטה", "העברה לארכיון"]
    assert [(e[0], e[2]) for e in tab.menu_entries(None)] == [("נושא ראשי חדש", True)]
    menus = []
    monkeypatch.setattr(common, "popup_menu", lambda parent, pos, entries: menus.append(entries))
    tab.tree.customContextMenuRequested.emit(tab.tree.visualItemRect(item).center())
    assert tab.current_item() is item and len(menus) == 1


def test_subject_usage_counts_are_real(page, writable, ui):
    ids = make_tree(writable)
    project = store.insert(
        writable, "project", {"name": "פ", "name_norm": "פ", "subject_id": ids["סינתזה"]}, kind="project"
    )
    store.insert(
        writable, "task",
        {"title": "מ", "title_norm": "מ", "project_id": project, "subject_id": ids["סינתזה"]}, kind="task",
    )
    page.refresh()
    tab = page.show_tab("subject")
    assert subject_item(tab, "סינתזה").text(1) == "פרויקטים: 1 · משימות: 1"
    select_item(tab, "סינתזה")
    tab.archive_button.click()
    assert "פרויקטים: 1 · משימות: 1" in ui.confirms[-1][0]


def test_subjects_read_only_view_only(ro_page, ui, monkeypatch, qtbot):
    tab = ro_page.show_tab("subject")
    assert not any(b.isEnabled() for b in (tab.add_root_button, tab.add_child_button, tab.move_button, tab.archive_button))
    assert tab.add_root_button.toolTip() == t("widgets.read_only_tooltip")
    first = tab.tree.topLevelItem(0)
    tab.tree.setCurrentItem(first)
    assert not tab.edit_button.isEnabled()
    qtbot.keyClick(tab.tree, Qt.Key.Key_Delete)
    qtbot.keyClick(tab.tree, Qt.Key.Key_Down, ALT)
    assert ui.confirms == []
    seen = []

    def view(dialog):
        seen.append((dialog.windowTitle(), dialog.name_edit.isEnabled(), dialog.choose_button.isEnabled()))
        dialog.reject()

    script(monkeypatch, SubjectDialog, view)
    qtbot.keyClick(tab.tree, Qt.Key.Key_Return)
    assert seen == [("פרטי נושא", False, False)]
    assert [e[2] for e in tab.menu_entries(first) if e is not None][0] is True
    assert not any(e[2] for e in tab.menu_entries(first)[1:] if e is not None)
    tab.move_selected()  # even called directly nothing happens (and the service would refuse)
    assert ui.errors == []


# ------------------------------------------------------------------------------------------------ status labels


def groups(tab) -> list[tuple[str, list[str]]]:
    """(group title, visible label names) in display order."""
    out = []
    for i in range(tab.tree.topLevelItemCount()):
        group = tab.tree.topLevelItem(i)
        out.append((group.text(0), [ch.text(0) for ch in child_items(group) if not ch.isHidden() and ch.data(0, KIND_ROLE) == "label"]))
    return out


def label_item(tab, name: str) -> QTreeWidgetItem:
    return next(i for _d, i in walk(tab.tree) if i.text(0) == name and i.data(0, KIND_ROLE) == "label")


def select_label(tab, name: str) -> int:
    item = label_item(tab, name)
    tab.tree.setCurrentItem(item)
    return int(item.data(0, ID_ROLE))


def defaults(conn) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {s: [] for s in STATES}
    for r in c.list_status_labels(conn):
        if r["is_default"]:
            out[r["semantic"]].append(r["name"])
    return out


STATE_TITLES = ["טרם התחיל", "בביצוע", "בהמתנה", "חסום", "מוקפא", "הושלם", "בוטל"]


def labelled(session):
    """One or two labels per state; returns {name: id}."""
    ids = {}
    for state, label in zip(STATES, ("חדש", "בעבודה", "ממתין", "תקוע", "מוקפא", "סיום", "ננטש"), strict=True):
        ids[label] = c.create_status_label(session, label, state)
    ids["בבדיקה"] = c.create_status_label(session, "בבדיקה", "in_progress", color=BLUE)
    return ids


def test_status_labels_are_grouped_by_execution_state_in_order(page, writable):
    labelled(writable)
    page.refresh()
    tab = page.show_tab("status")
    assert [g for g, _l in groups(tab)] == STATE_TITLES
    assert dict(groups(tab))["בביצוע"] == ["בעבודה", "בבדיקה"]
    assert dict(groups(tab))["בוטל"] == ["ננטש"]
    assert [tab.tree.headerItem().text(i) for i in range(5)] == ["תווית", "ברירת מחדל", "צבע", "שימוש", "מצב"]
    work = label_item(tab, "בעבודה")
    assert work.text(1) == "ברירת מחדל" and not work.icon(1).isNull(), "the default is explicit: icon plus text"
    assert label_item(tab, "בבדיקה").text(1) == "" and label_item(tab, "בבדיקה").text(2) == "כחול"
    assert label_item(tab, "בבדיקה").text(3) == t("clsui.usage.none") and work.text(4) == "פעיל"
    assert not tab.tree.alternatingRowColors() and not tab.tree.rootIsDecorated()


def test_state_groups_are_always_listed_and_say_when_empty(page, writable):
    c.create_status_label(writable, "בעבודה", "in_progress")
    page.refresh()
    tab = page.show_tab("status")
    assert [g for g, _l in groups(tab)] == STATE_TITLES
    note = tab.tree.topLevelItem(0).child(0)
    assert note.text(0) == "אין תוויות פעילות במצב זה" and not (note.flags() & Qt.ItemFlag.ItemIsSelectable)
    assert tab.tree.topLevelItem(1).child(0).data(0, KIND_ROLE) == "label"


def test_add_label_preselects_the_state_of_the_selection_and_the_first_label_is_the_default(page, writable, monkeypatch):
    labelled(writable)
    c.create_status_label(writable, "חדש יותר", "not_started")
    page.refresh()
    tab = page.show_tab("status")
    tab.tree.setCurrentItem(tab.tree.topLevelItem(2))  # the "waiting" group header
    assert tab.selected_id() is None and tab.selected_state() == "waiting"
    assert not tab.edit_button.isEnabled() and tab.add_button.isEnabled()
    seen = []

    def steps(dialog):
        seen.append((dialog.state_combo.value(), dialog.default_box.isChecked(), dialog.default_box.isEnabled(), dialog.default_hint.text()))
        dialog.name_edit.setText("ממתין ללקוח")
        dialog.color_picker._buttons[RED].click()
        dialog.save_button.click()

    script(monkeypatch, StatusLabelDialog, steps)
    tab.add_button.click()
    assert seen[0][:3] == ("waiting", False, True) and "ממתין" in seen[0][3], "the current default is named"
    assert dict(groups(tab))["בהמתנה"] == ["ממתין", "ממתין ללקוח"]
    assert defaults(writable.conn)["waiting"] == ["ממתין"], "an extra label is not a default unless asked"
    assert tab.selected_id() == c.list_status_labels(writable.conn, semantic="waiting")[-1]["id"]


def test_the_first_label_of_a_state_is_forced_default_in_the_dialog(writable):
    dialog = StatusLabelDialog(writable, semantic="blocked")
    assert dialog.default_box.isChecked() and not dialog.default_box.isEnabled()
    assert dialog.default_hint.text() == t("clsui.status.default_first")
    dialog.name_edit.setText("חסום")
    dialog.save_button.click()
    assert defaults(writable.conn)["blocked"] == ["חסום"]


def test_default_checkbox_follows_the_state_and_makes_the_new_label_the_default(writable):
    c.create_status_label(writable, "בעבודה", "in_progress")
    dialog = StatusLabelDialog(writable)  # no state given: the first one
    assert dialog.state_combo.value() == "not_started" and dialog.default_box.isChecked() and not dialog.default_box.isEnabled()
    dialog.state_combo.set_value("in_progress")
    assert dialog.default_box.isEnabled() and not dialog.default_box.isChecked()
    assert dialog.default_hint.text() == t("clsui.status.current_default", name="בעבודה")
    dialog.default_box.setChecked(True)
    dialog.state_combo.set_value("waiting")  # forced on (no label there) ...
    assert dialog.default_box.isChecked() and not dialog.default_box.isEnabled()
    dialog.state_combo.set_value("in_progress")  # ... and the earlier choice is remembered
    assert dialog.default_box.isEnabled() and dialog.default_box.isChecked()
    dialog.name_edit.setText("בעבודה עמוקה")
    dialog.save_button.click()
    assert defaults(writable.conn)["in_progress"] == ["בעבודה עמוקה"]


def test_edit_label_locks_the_state_and_explains_the_default(writable, monkeypatch):
    ids = labelled(writable)
    default_dialog = StatusLabelDialog(writable, label_id=ids["בעבודה"])
    assert not default_dialog.state_combo.isEnabled() and default_dialog.state_combo.value() == "in_progress"
    assert default_dialog.default_box.isChecked() and not default_dialog.default_box.isEnabled()
    assert default_dialog.default_hint.text() == t("clsui.status.default_is_current")
    other = StatusLabelDialog(writable, label_id=ids["בבדיקה"])
    assert other.default_box.isEnabled() and not other.default_box.isChecked()
    assert other.color_picker.value() == BLUE and other.name_edit.text() == "בבדיקה" and not other.is_dirty()
    other.name_edit.setText("בבדיקה סופית")
    other.default_box.setChecked(True)  # rename and take over the default in one save
    other.save_button.click()
    assert defaults(writable.conn)["in_progress"] == ["בבדיקה סופית"]
    assert c.get_status_label(writable.conn, ids["בבדיקה"])["semantic"] == "in_progress"
    c.archive_status_label(writable, ids["בעבודה"])
    archived = StatusLabelDialog(writable, label_id=ids["בעבודה"])
    assert not archived.default_box.isEnabled() and not archived.default_box.isChecked()
    assert archived.default_hint.text() == t("clsui.status.default_archived")


def test_status_label_dialog_errors_inline(writable):
    ids = labelled(writable)
    dialog = StatusLabelDialog(writable, semantic="completed")
    dialog.name_edit.setText("בעבודה")  # exists (in another state): names are unique across all labels
    dialog.save_button.click()
    assert dialog.error_label.text() == t("error.duplicate_name")
    dialog.name_edit.setText("")
    dialog.save_button.click()
    assert dialog.error_label.text() == t("error.required")
    edit = StatusLabelDialog(writable, label_id=ids["בבדיקה"])
    edit.name_edit.setText("ת" * 200)
    edit.save_button.click()
    assert edit.error_label.text() == t("error.too_long", limit=c.NAME_MAX)
    assert c.get_status_label(writable.conn, ids["בבדיקה"])["name"] == "בבדיקה"


def test_set_default_button_swaps_the_default_within_the_state(page, writable, ui):
    ids = labelled(writable)
    page.refresh()
    tab = page.show_tab("status")
    select_label(tab, "בעבודה")
    assert not tab.default_button.isEnabled(), "already the default"
    select_label(tab, "בבדיקה")
    assert tab.default_button.isEnabled()
    tab.default_button.click()
    assert defaults(writable.conn)["in_progress"] == ["בבדיקה"] and ui.errors == []
    assert label_item(tab, "בבדיקה").text(1) == "ברירת מחדל" and label_item(tab, "בעבודה").text(1) == ""
    assert tab.selected_id() == ids["בבדיקה"] and not tab.default_button.isEnabled()
    for state, names_ in defaults(writable.conn).items():
        assert len(names_) == 1, f"exactly one default for {state}"


def test_archiving_the_only_active_label_of_a_state_shows_the_service_error(page, writable, ui):
    ids = labelled(writable)
    page.refresh()
    tab = page.show_tab("status")
    select_label(tab, "תקוע")
    tab.archive_button.click()
    assert len(ui.confirms) == 1  # the user is asked, the service has the last word
    assert error_text(ui) == t("error.state_needs_label", state_label="חסום")
    assert "חסום" in error_text(ui)
    assert c.get_status_label(writable.conn, ids["תקוע"])["archived_at"] is None
    assert label_item(tab, "תקוע").text(4) == "פעיל" and tab.selected_id() == ids["תקוע"]


def test_archiving_a_default_label_names_its_successor_and_promotes_it(page, writable, ui, qtbot):
    ids = labelled(writable)
    page.refresh()
    tab = page.show_tab("status")
    select_label(tab, "בעבודה")
    qtbot.keyClick(tab.tree, Qt.Key.Key_Delete)
    text = ui.confirms[-1][0]
    assert "ברירת המחדל תעבור לתווית \"בבדיקה\"" in text and "ימשיכו להציג" in text
    assert c.get_status_label(writable.conn, ids["בעבודה"])["archived_at"] is not None
    assert defaults(writable.conn)["in_progress"] == ["בבדיקה"], "the label named in the confirmation is the one promoted"
    select_label(tab, "בבדיקה")  # now the default AND the only active label of its state
    tab.archive_button.click()
    assert "ברירת המחדל תעבור" not in ui.confirms[-1][0], "no successor to name for the only label left"
    assert error_text(ui) == t("error.state_needs_label", state_label="בביצוע")
    assert defaults(writable.conn)["in_progress"] == ["בבדיקה"]


def test_a_non_default_label_archives_without_touching_the_default(page, writable, ui):
    labelled(writable)
    page.refresh()
    tab = page.show_tab("status")
    select_label(tab, "בבדיקה")
    tab.archive_button.click()
    assert "ברירת המחדל תעבור" not in ui.confirms[-1][0]
    assert defaults(writable.conn)["in_progress"] == ["בעבודה"] and dict(groups(tab))["בביצוע"] == ["בעבודה"]


def test_restore_label_is_default_only_when_its_state_has_none(page, writable):
    ids = labelled(writable)
    c.archive_status_label(writable, ids["בבדיקה"])
    page.refresh()
    tab = page.show_tab("status")
    tab.show_archived.setChecked(True)
    assert dict(groups(tab))["בביצוע"] == ["בעבודה", "בבדיקה"]
    item = label_item(tab, "בבדיקה")
    assert item.text(4) == "בארכיון" and item.text(1) == "" and item.data(0, ARCHIVED_ROLE)
    select_label(tab, "בבדיקה")
    assert tab.archive_button.text() == "שחזור" and not tab.default_button.isEnabled() and not tab.move_up_button.isEnabled()
    tab.archive_button.click()
    assert defaults(writable.conn)["in_progress"] == ["בעבודה"] and not c.get_status_label(writable.conn, ids["בבדיקה"])["archived_at"]


def test_label_order_moves_only_within_the_state(page, writable, qtbot):
    ids = labelled(writable)
    ids["שלישית"] = c.create_status_label(writable, "שלישית", "in_progress")
    page.refresh()
    tab = page.show_tab("status")
    select_label(tab, "בבדיקה")
    assert enabled(tab.move_up_button, tab.move_down_button) == [True, True]
    tab.move_up_button.click()
    assert dict(groups(tab))["בביצוע"] == ["בבדיקה", "בעבודה", "שלישית"]
    assert tab.selected_id() == ids["בבדיקה"] and enabled(tab.move_up_button, tab.move_down_button) == [False, True]
    qtbot.keyClick(tab.tree, Qt.Key.Key_Down, ALT)
    qtbot.keyClick(tab.tree, Qt.Key.Key_Down, ALT)
    assert dict(groups(tab))["בביצוע"] == ["בעבודה", "שלישית", "בבדיקה"]
    assert not tab.move_down_button.isEnabled(), "the next row on screen belongs to another state"
    select_label(tab, "חדש")
    assert enabled(tab.move_up_button, tab.move_down_button) == [False, False], "a state's only label"


def test_label_search_hides_groups_without_matches(page, writable):
    labelled(writable)
    page.refresh()
    tab = page.show_tab("status")
    tab.search.setText("בדיקה")
    tab.search.flush()
    assert [(g, ls) for g, ls in groups(tab) if ls] == [("בביצוע", ["בבדיקה"])]
    assert [tab.tree.topLevelItem(i).isHidden() for i in range(7)] == [True, False, True, True, True, True, True]
    tab.search.setText("אין כזה")
    tab.search.flush()
    assert tab.showing_no_results()
    tab.empty.action_button.click()
    assert tab.search.text() == "" and not any(tab.tree.topLevelItem(i).isHidden() for i in range(7))


def test_status_empty_state_and_activation(page, writable, monkeypatch, qtbot):
    tab = page.show_tab("status")
    assert tab.showing_placeholder() and tab.empty.action_button.text() == "תווית חדשה" and not tab.move_strip.isVisible()
    script(monkeypatch, StatusLabelDialog, fill_and_save("טיוטה"))
    tab.empty.action_button.click()
    assert dict(groups(tab))["טרם התחיל"] == ["טיוטה"]
    seen = []
    script(monkeypatch, StatusLabelDialog, lambda d: (seen.append(d.windowTitle()), d.reject()))
    qtbot.keyClick(tab.tree, Qt.Key.Key_Return)  # on the selected label: edit
    assert seen == ["עריכת תווית מצב"]
    tab.tree.setCurrentItem(tab.tree.topLevelItem(0))
    qtbot.keyClick(tab.tree, Qt.Key.Key_Return)  # on a group header: nothing
    assert seen == ["עריכת תווית מצב"]


def test_status_context_menu_and_usage(page, writable, monkeypatch, ui):
    ids = labelled(writable)
    store.insert(
        writable, "project", {"name": "פ", "name_norm": "פ", "status_label_id": ids["בבדיקה"]}, kind="project"
    )
    page.refresh()
    tab = page.show_tab("status")
    assert label_item(tab, "בבדיקה").text(3) == "פרויקטים: 1"
    labels = [e[0] for e in tab.menu_entries(label_item(tab, "בבדיקה")) if e is not None]
    assert labels == ["עריכה", "קביעה כברירת מחדל", "הזזה למעלה", "הזזה למטה", "העברה לארכיון"]
    states = {e[0]: e[2] for e in tab.menu_entries(label_item(tab, "בעבודה")) if e is not None}
    assert states["קביעה כברירת מחדל"] is False, "already the default"
    assert [e[0] for e in tab.menu_entries(tab.tree.topLevelItem(0))] == ["תווית חדשה"]
    menus = []
    monkeypatch.setattr(common, "popup_menu", lambda parent, pos, entries: menus.append(entries))
    tab.tree.customContextMenuRequested.emit(tab.tree.visualItemRect(label_item(tab, "בבדיקה")).center())
    assert len(menus) == 1 and tab.selected_id() == ids["בבדיקה"]
    next(e for e in menus[0] if e and e[0] == "קביעה כברירת מחדל")[1]()
    assert defaults(writable.conn)["in_progress"] == ["בבדיקה"]
    tab.archive_selected()
    assert "פרויקטים: 1" in ui.confirms[-1][0]


def test_status_read_only(ro_page, ui, monkeypatch, qtbot):
    tab = ro_page.show_tab("status")
    assert not any(b.isEnabled() for b in (tab.add_button, tab.edit_button, tab.default_button, tab.archive_button))
    assert tab.add_button.toolTip() == t("widgets.read_only_tooltip")
    item = next(i for _d, i in walk(tab.tree) if i.data(0, KIND_ROLE) == "label")
    tab.tree.setCurrentItem(item)
    assert not tab.edit_button.isEnabled() and not tab.default_button.isEnabled()
    qtbot.keyClick(tab.tree, Qt.Key.Key_Delete)
    qtbot.keyClick(tab.tree, Qt.Key.Key_Up, ALT)
    tab.set_default_selected()
    tab.restore_selected()
    assert ui.confirms == [] and ui.errors == []
    seen = []

    def view(dialog):
        seen.append((dialog.windowTitle(), dialog.name_edit.isEnabled(), dialog.state_combo.isEnabled(),
                     dialog.default_box.isEnabled(), dialog.save_button))
        dialog.reject()

    script(monkeypatch, StatusLabelDialog, view)
    qtbot.keyClick(tab.tree, Qt.Key.Key_Return)
    assert seen == [("פרטי תווית מצב", False, False, False, None)]
    entries = tab.menu_entries(item)
    assert entries[0][0] == t("clsui.view") and entries[0][2] and not any(e[2] for e in entries[1:] if e)


def test_empty_state_action_is_disabled_in_a_read_only_session(controller, make_workspace, qtbot):
    session = ws.open_workspace(make_workspace(seed=None), read_only=True, actor="בודק")
    page = ClassificationPage(controller, session)
    qtbot.addWidget(page)
    page.show()
    try:
        for key in TAB_KEYS:
            tab = page.show_tab(key)
            empty = tab.view.empty if hasattr(tab, "view") else tab.empty
            assert empty.action_button.isVisible() and not empty.action_button.isEnabled(), key
            assert empty.action_button.toolTip() == t("widgets.read_only_tooltip"), key
    finally:
        page.close()
        session.close()


# ------------------------------------------------------------------------------------------------ editors on their own


def test_named_item_dialog_asks_before_discarding_and_marks_edits(writable, ui):
    dialog = NamedItemDialog(writable, "tag")
    dialog.show()
    dialog.reject()  # nothing typed: closes silently
    assert ui.confirms == [] and not dialog.isVisible()
    dialog = NamedItemDialog(writable, "tag")
    dialog.show()
    dialog.name_edit.setText("חדשה")
    ui.answer = False
    dialog.reject()
    assert dialog.isVisible() and ui.confirms[-1][1]["yes"] == "סגירה ללא שמירה" and ui.confirms[-1][1]["no"] == "המשך עריכה"
    ui.answer = True
    dialog.reject()
    assert not dialog.isVisible() and c.list_tags(writable.conn, True) == []
    dialog = NamedItemDialog(writable, "tag")
    dialog.color_picker._buttons[RED].click()  # a colour change alone is an edit too
    assert dialog.is_dirty()


def test_named_item_dialog_prefills_and_a_vanished_row_is_refused(writable):
    tag = c.create_tag(writable, "קיימת", color=GREEN)
    dialog = NamedItemDialog(writable, "tag", item_id=tag)
    assert dialog.name_edit.text() == "קיימת" and dialog.color_picker.value() == GREEN and not dialog.is_dirty()
    assert dialog.windowTitle() == "עריכת תגית"
    with pytest.raises(ValidationError) as info:
        NamedItemDialog(writable, "tag", item_id=999)
    assert info.value.code == "entity_not_found"
    with pytest.raises(ValidationError):
        SubjectDialog(writable, subject_id=999)
    with pytest.raises(ValidationError):
        StatusLabelDialog(writable, label_id=999)
    with pytest.raises(ValidationError):
        ParentChooserDialog(writable, subject_id=999)


@pytest.mark.parametrize("kind", ["category", "tag", "priority"])
def test_named_item_dialog_creates_and_updates_every_kind(writable, kind):
    new = NamedItemDialog(writable, kind)
    new.name_edit.setText("ראשון")
    new.color_picker._buttons[BLUE].click()
    new.save_button.click()
    assert new.result() == QDialog.DialogCode.Accepted and new.saved_id is not None
    edit = NamedItemDialog(writable, kind, item_id=new.saved_id)
    edit.name_edit.setText("שני")
    edit.color_picker._buttons[None].click()
    edit.save_button.click()
    getter = {"category": c.get_category, "tag": c.get_tag, "priority": c.get_priority}[kind]
    row = getter(writable.conn, new.saved_id)
    assert (row["name"], row["color"]) == ("שני", None) and edit.saved_id == new.saved_id


def test_editors_refuse_in_a_read_only_session(ro_session):
    for dialog in (
        NamedItemDialog(ro_session, "category"),
        SubjectDialog(ro_session),
        StatusLabelDialog(ro_session),
        ParentChooserDialog(ro_session),
    ):
        assert dialog.read_only and dialog.save_button is None
        assert [b.text() for b in dialog.buttons.buttons()] == ["סגירה"]
    named = NamedItemDialog(ro_session, "category")
    named.name_edit.setText("x")
    with pytest.raises(RMError):
        named.perform_save()  # even bypassing the disabled buttons the service refuses


def test_session_less_defaults_are_consistent_with_the_service(writable):
    """The dialog's idea of "the first label of a state" is the service's (no stale copy of the rule)."""
    dialog = StatusLabelDialog(writable, semantic="cancelled")
    dialog.name_edit.setText("בוטל")
    dialog.save_button.click()
    assert c.default_status_label(writable.conn, "cancelled")["id"] == dialog.saved_id
    second = StatusLabelDialog(writable, semantic="cancelled")
    assert second.default_box.isEnabled() and not second.default_box.isChecked()
    second.name_edit.setText("נדחה")
    second.save_button.click()
    assert c.default_status_label(writable.conn, "cancelled")["id"] == dialog.saved_id
