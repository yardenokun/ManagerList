"""The header of the main window: the "הוספת משימה" menu, Ctrl+N and the import menu.

The pages have their own test files. Message boxes and file pickers are replaced by the `dialogs` fixture.
"""

from __future__ import annotations

import re

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMenu, QToolButton

from manager_ist import excel
from manager_ist.ui.dashboard import DashboardPage
from manager_ist.ui.main_window import MainWindow
from manager_ist.ui.settings_page import SettingsPage
from manager_ist.ui.widgets import MENU_MARK, ltr

ADD_MENU = ["משימה חדשה", "העלאת רשימת משימות מקובץ Excel…", "הורדת תבנית לרשימת משימות…"]


@pytest.fixture
def window(ctx, qtbot):
    """The real main window on a synthetic workspace (the workspace fixture closes the database)."""
    win = MainWindow(ctx)
    win.resize(1366, 768)
    win.show()
    qtbot.waitExposed(win)
    yield win
    win.hide()
    win.deleteLater()


@pytest.fixture
def edits(ctx, monkeypatch):
    """Records the calls of ctx.edit_task instead of opening the dialog."""
    calls = []
    monkeypatch.setattr(ctx, "edit_task", lambda task_id=None, parent=None: calls.append((task_id, parent)) or False)
    return calls


def header_menu(window, title: str) -> QMenu:
    return next(b for b in window.findChildren(QToolButton) if b.text().startswith(title)).menu()


def pop_up(button) -> list[str]:
    """Opens the real drop-down menu of a button, returns the texts it shows and closes it again."""
    button.showMenu()
    menu = QApplication.activePopupWidget()
    assert isinstance(menu, QMenu)
    texts = [a.text() for a in menu.actions()]
    menu.close()
    return texts


def test_the_add_button_opens_a_menu_instead_of_the_dialog(window, edits):
    button = window.add_button
    assert button.text() == f"הוספת משימה {MENU_MARK}" and button.accessibleName() == "הוספת משימה"
    assert button.objectName() == "primary" and not button.icon().isNull()
    assert pop_up(button) == ADD_MENU == [a.text() for a in button.menu().actions()]
    assert edits == []  # nothing opened by pressing the button


def test_new_task_in_the_add_menu_opens_the_dialog_over_the_window(window, edits):
    window.add_button.menu().actions()[0].trigger()
    assert edits == [(None, window)]


def test_the_add_menu_reaches_the_excel_dialogs(window, edits, dialogs, tmp_path):
    actions = window.add_button.menu().actions()
    dialogs.expect("pick_open_file", None)
    actions[1].trigger()
    assert [name for name, *_ in dialogs.calls] == ["pick_open_file"]  # cancelled: nothing else happens
    target = str(tmp_path / "תבנית.xlsx")
    dialogs.expect("pick_save_file", target)
    dialogs.expect("say")
    actions[2].trigger()
    headers, rows = excel.read_workbook(target)["משימות"]
    assert headers == [header for _, header in excel.IMPORT_FIELDS] and rows == []
    assert ltr(target) in dialogs.texts("say")[0] and edits == []


def test_ctrl_n_still_opens_the_new_task_dialog_directly(window, edits):
    QTest.keyClick(window, Qt.Key.Key_N, Qt.KeyboardModifier.ControlModifier)
    assert edits == [(None, window)] and QApplication.activePopupWidget() is None  # no menu in between
    shortcuts = [s.key() for s in window.findChildren(QShortcut)]
    assert QKeySequence("Ctrl+N") in shortcuts


def test_the_add_menu_survives_a_theme_switch(window, edits):
    window.build()  # what switching the theme does: the header is built again
    assert window.add_button.text() == f"הוספת משימה {MENU_MARK}"
    assert [a.text() for a in window.add_button.menu().actions()] == ADD_MENU
    window.add_button.menu().actions()[0].trigger()
    assert edits == [(None, window)]


def test_the_import_menu_also_saves_the_template_of_a_task_list(window, dialogs, tmp_path):
    menu = header_menu(window, "ייבוא")
    texts = [a.text() for a in menu.actions()]
    assert texts == [
        *ADD_MENU[1:],  # the same words as in the menu of the add button
        "ייבוא פרויקט ומשימותיו מתבנית...",
        "שמירת תבנית לייבוא פרויקט...",
    ]
    target = str(tmp_path / "רשימה.xlsx")
    dialogs.expect("pick_save_file", target)
    dialogs.expect("say")
    menu.actions()[1].trigger()
    assert dialogs.calls[0][1][2] == "תבנית רשימת משימות.xlsx"
    assert excel.read_workbook(target)["משימות"][0] == [header for _, header in excel.IMPORT_FIELDS]


def test_at_the_minimum_width_no_header_button_is_squeezed_below_its_size_hint(window, ctx):
    ctx.workspace.prefs["workbook"]["refreshed_at"] = "2026-12-10T10:00:00"  # with "stale": the refresh button shows
    ctx.data_changed.emit()
    window.resize(1100, 680)  # the documented minimum
    QApplication.processEvents()
    assert window.width() == 1100 and window.stale_button.isVisible()
    buttons = [window.stale_button, window.add_button, window.import_button, window.export_button]
    for button in buttons:  # a narrower button draws its text as "…"
        assert button.width() >= button.sizeHint().width(), button.text()
    assert window.import_button.text() == f"ייבוא {MENU_MARK}" and window.export_button.text() == f"ייצוא {MENU_MARK}"
    assert window.stale_button.toolTip() == "חוברת העבודה לא מעודכנת - לחיצה מרעננת אותה"  # the full sentence


def test_the_header_buttons_keep_their_width_after_a_theme_switch(window, ctx):
    ctx.workspace.prefs["workbook"]["refreshed_at"] = "2026-12-10T10:00:00"
    window.resize(1100, 680)
    window.build()  # what switching the theme does: the header is built again, the buttons are measured again
    window.centralWidget().show()
    QApplication.processEvents()
    assert window.stale_button.isVisible()
    for button in (window.stale_button, window.add_button, window.import_button, window.export_button):
        assert button.width() >= button.sizeHint().width(), button.text()


def test_the_window_texts_are_hebrew_but_for_the_word_excel(window, latin_leftovers):
    assert latin_leftovers(window) == []
    menu_texts = [a.text() for a in window.add_button.menu().actions()]
    allowed = [text.replace("Excel", "").replace("Outlook", "") for text in menu_texts]  # the product names
    assert [t for t in allowed if re.search("[A-Za-z]", t)] == []


# ------------------------------------------------------------------------------------------ the settings page


def people_listed(page: SettingsPage) -> list[str]:
    table = page.editors["person"].table
    return [table.item(row, 0).text() for row in range(table.rowCount())]


def test_the_settings_page_is_built_the_first_time_it_is_shown(window):
    assert window.settings_page is None and window.stack.count() == 2
    window.show_page(2)
    page = window.settings_page
    assert isinstance(page, SettingsPage) and window.stack.count() == 3 and window.stack.widget(2) is page
    assert window.stack.currentWidget() is page and page.isVisible() and window._nav.checkedId() == 2
    window.show_page(0)
    window.show_page(2)
    assert window.settings_page is page and window.stack.count() == 3  # built once, kept for the session


def test_the_settings_page_built_later_lists_what_was_added_before(window, ctx, qtbot):
    ctx.repo.add_person("דנה לוי")
    with qtbot.waitSignal(ctx.data_changed, timeout=2000):
        pass  # a change while there is no settings page yet reaches nobody and breaks nothing
    window.show_page(2)
    assert "דנה לוי" in people_listed(window.settings_page)


def test_a_workspace_with_a_settings_password_shows_the_lock_screen_at_the_first_visit(window, ctx):
    ctx.repo.set_settings_password("", "סיסמה1")
    ctx.settings_unlocked = False
    window.show_page(2)
    page = window.settings_page
    assert page.gate.currentWidget() is page.lock_screen and page.lock_screen.isVisible()
    assert not page.stack.isVisible()


# ------------------------------------------------------------------------------------------ hidden pages


def dashboard_snapshot(page: DashboardPage) -> tuple:
    """What a dashboard shows: cards, chart, urgent list, table rows, count and filter choices."""
    rows = page.table.model()
    return (
        {key: card.value.text() for key, card in page.cards.items()},
        [(piece.label, piece.count) for piece in page.donut.ring.slices],
        [item.task_id for item in page.urgent_items],
        [rows.index(row, 1).data() for row in range(rows.rowCount())],
        page.count_label.text(),
        {name: [box.itemText(i) for i in range(box.count())] for name, box in page.filter_panel.combos.items()},
    )


def settings_snapshot(page: SettingsPage) -> dict:
    """Every list of the settings page with the number of tasks that use each item."""
    return {
        name: [
            (editor.table.item(row, 0).text(), editor.table.item(row, editor._state_column - 1).text())
            for row in range(editor.table.rowCount())
        ]
        for name, editor in page.editors.items()
    }


def test_a_write_redraws_the_page_in_view_and_the_hidden_pages_when_they_are_shown(window, ctx, qtbot):
    window.show_page(2)  # the settings page exists, and is hidden again
    window.show_page(1)
    with qtbot.waitSignal(ctx.data_changed, timeout=2000):
        ctx.repo.add_person("דנה לוי")
        ctx.repo.save_task({"title": "נשמרה כשהלוח היה מוסתר"}, [], [])
    assert window.tasks_page.table.model().rowCount() == 1  # the page in view redraws at once
    hidden = (window.dashboard, window.dashboard.filter_panel, window.settings_page)
    assert all(page._stale for page in hidden) and not window.tasks_page.filter_panel._stale
    assert window.dashboard.cards["total"].value.text() == "0"  # nobody sees it: it did not redraw

    window.show_page(0)
    fresh = DashboardPage(ctx)
    qtbot.addWidget(fresh)
    assert not any(page._stale for page in hidden[:2]) and window.dashboard.cards["total"].value.text() == "1"
    assert dashboard_snapshot(window.dashboard) == dashboard_snapshot(fresh)
    window.show_page(2)
    assert not window.settings_page._stale and "דנה לוי" in people_listed(window.settings_page)
    assert settings_snapshot(window.settings_page) == settings_snapshot(SettingsPage(ctx))


def test_a_filter_set_on_the_tasks_page_reaches_the_dashboard_when_it_is_shown(window, ctx, qtbot):
    for title in ("רבעון ראשון", "רבעון שני", "דוח שנתי"):
        ctx.repo.save_task({"title": title}, [], [])
    qtbot.waitUntil(lambda: window.dashboard.cards["total"].value.text() == "3", timeout=2000)
    window.show_page(1)
    ctx.filters.set(text="רבעון")
    assert window.tasks_page.table.model().rowCount() == 2 and window.dashboard._stale
    assert window.dashboard.cards["total"].value.text() == "3"  # the hidden dashboard did not redraw
    window.show_page(0)
    fresh = DashboardPage(ctx)
    qtbot.addWidget(fresh)
    assert window.dashboard.cards["total"].value.text() == "2"
    assert dashboard_snapshot(window.dashboard) == dashboard_snapshot(fresh)
