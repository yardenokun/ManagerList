"""The two colour themes: the colour sets, switching and remembering the choice, and what a switch redraws."""

import json
import re
from pathlib import Path

import pytest
import shiboken6
from PySide6.QtGui import QColor, QShortcut
from PySide6.QtWidgets import QWidget

from manager_ist import logic, workspace
from manager_ist.ui import app, donut, main_window, task_table
from manager_ist.ui.app import COLORS, DARK, DEADLINE_COLORS, LIGHT, THEMES, apply_theme, resource_path, theme_name
from manager_ist.ui.context import AppContext
from manager_ist.ui.dashboard import DashboardPage
from manager_ist.ui.launcher import LauncherWindow
from manager_ist.ui.main_window import MainWindow

HEX = re.compile(r"^#[0-9A-Fa-f]{6}$")


def luminance(color: str) -> float:
    def channel(c: float) -> float:
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

    value = QColor(color)
    return 0.2126 * channel(value.redF()) + 0.7152 * channel(value.greenF()) + 0.0722 * channel(value.blueF())


def contrast(a: str, b: str) -> float:
    high, low = sorted((luminance(a), luminance(b)), reverse=True)
    return (high + 0.05) / (low + 0.05)


# ------------------------------------------------------------------------------------------ the colour sets


def test_both_themes_define_the_same_tokens_and_states():
    assert set(LIGHT) == set(DARK)
    assert {name: set(deadline) for name, (_c, deadline) in THEMES.items()} == {
        "light": set(DEADLINE_COLORS),
        "dark": set(DEADLINE_COLORS),
    }
    for colors, deadline in THEMES.values():
        assert all(HEX.match(value) for value in colors.values())
        assert all(len(triple) == 3 and all(HEX.match(v) for v in triple) for triple in deadline.values())


@pytest.mark.parametrize("name", ["light", "dark"])
def test_text_is_readable_on_its_background_in_both_themes(name):
    colors, deadline = THEMES[name]
    for state, (_dot, text, soft) in deadline.items():
        assert contrast(text, soft) >= 4.5, (name, state)
        assert contrast(text, colors["surface"]) >= 4.5, (name, state)
    for foreground, background in (
        ("text", "surface"), ("text", "bg"), ("text", "surface_alt"), ("muted", "surface"), ("muted", "bg"),
        ("accent_text", "accent"), ("accent_text", "accent_hover"), ("danger", "surface"),
        ("danger", "danger_soft"), ("accent", "surface"), ("text", "selection"), ("text", "accent_soft"),
    ):  # fmt: skip
        assert contrast(colors[foreground], colors[background]) >= 4.5, (name, foreground, background)
    assert contrast(colors["disabled"], colors["bg"]) >= 3


def test_the_dark_theme_is_dark_grey_and_the_light_one_is_light():
    assert luminance(DARK["bg"]) < 0.05 and luminance(DARK["surface"]) < 0.06
    assert luminance(DARK["text"]) > 0.6
    assert luminance(LIGHT["surface"]) > 0.9 and luminance(LIGHT["text"]) < 0.05
    for name in ("bg", "surface", "surface_alt"):  # a neutral grey with at most a cool tint
        color = QColor(DARK[name])
        assert max(color.red(), color.green(), color.blue()) - min(color.red(), color.green(), color.blue()) <= 16


def test_in_the_dark_theme_the_dots_and_slices_are_visible_on_the_cards():
    for state, (dot, _text, _soft) in THEMES["dark"][1].items():
        assert contrast(dot, DARK["surface"]) >= 3, state
    for color in (DARK["blue"], DARK["yellow"], donut.GREY, *donut.PALETTE_DARK):
        assert contrast(color, DARK["surface"]) >= 3, color
    assert len(set(donut.PALETTE_DARK)) == len(donut.PALETTE_DARK) == len(donut.PALETTE)


# ------------------------------------------------------------------------------------------ switching


def test_the_default_is_the_light_theme_and_it_changes_the_tokens_in_place(qapp):
    assert theme_name() == "light" and COLORS == LIGHT and dict(DEADLINE_COLORS) == dict(THEMES["light"][1])
    same_dictionary = COLORS
    app.set_theme("dark")
    assert theme_name() == "dark" and COLORS is same_dictionary and COLORS == DARK
    assert dict(DEADLINE_COLORS) == dict(THEMES["dark"][1])
    app.set_theme("light")
    assert COLORS == LIGHT


def test_icons_drawn_in_the_old_colours_are_forgotten(qapp):
    def top_left_ink(theme_icon) -> set[int]:
        image = theme_icon.pixmap(24, 24).toImage()
        return {image.pixel(x, y) & 0xFFFFFF for x in range(image.width()) for y in range(image.height())
                if image.pixelColor(x, y).alpha() > 200}  # fmt: skip

    light = top_left_ink(app.icon("plus"))
    apply_theme(qapp, "dark")
    dark = top_left_ink(app.icon("plus"))
    assert light and dark and light != dark
    assert QColor(COLORS["muted"]).rgb() & 0xFFFFFF in dark


def test_apply_theme_restyles_the_whole_application(qapp):
    apply_theme(qapp, "dark")
    assert qapp.palette().window().color() == QColor(DARK["bg"])
    assert qapp.palette().text().color() == QColor(DARK["text"])
    assert DARK["bg"] in qapp.styleSheet() and LIGHT["bg"] not in qapp.styleSheet()
    apply_theme(qapp, "light")
    assert qapp.palette().window().color() == QColor(LIGHT["bg"])
    assert LIGHT["bg"] in qapp.styleSheet() and DARK["bg"] not in qapp.styleSheet()


def test_the_stylesheet_of_each_theme_is_complete_and_uses_files_that_exist(qapp):
    for name in ("light", "dark"):
        apply_theme(qapp, name)
        qss = qapp.styleSheet()
        assert "$" not in qss and "None" not in qss
        files = re.findall(r'url\("([^"]+)"\)', qss)
        assert len(files) == 6  # the drop-down arrow, four chevrons and the check mark
        for path in files:
            assert Path(path).is_file(), path
            assert ("-dark" in path) == (name == "dark"), path  # the arrows and the check mark of the right theme


def test_the_dark_arrows_are_light_and_the_light_ones_are_dark():
    for dark_file in ("arrow-down-dark", "chevron-up-dark", "chevron-down-dark", "chevron-left-dark", "chevron-right-dark"):
        stroke = re.search(r'stroke="(#[0-9A-Fa-f]{6})"', resource_path(f"theme/{dark_file}.svg").read_text("utf-8"))
        assert stroke and contrast(stroke.group(1), DARK["surface"]) >= 4.5, dark_file
    stroke = re.search(r'stroke="(#[0-9A-Fa-f]{6})"', resource_path("theme/arrow-down-light.svg").read_text("utf-8"))
    assert stroke and contrast(stroke.group(1), LIGHT["surface"]) >= 4.5
    for name, background in (("check-light", LIGHT["accent"]), ("check-dark", DARK["accent"])):
        mark = re.search(r'stroke="(#[0-9A-Fa-f]{6})"', resource_path(f"theme/{name}.svg").read_text("utf-8"))
        assert mark and contrast(mark.group(1), background) >= 4.5, name


def test_the_deadline_dot_of_the_task_table_follows_the_theme(qapp):
    light = task_table._dot(logic.DEADLINE_OVERDUE).pixmap(12, 12).toImage()
    apply_theme(qapp, "dark")
    dark = task_table._dot(logic.DEADLINE_OVERDUE).pixmap(12, 12).toImage()
    middle = (light.width() // 2, light.height() // 2)
    assert light.pixelColor(*middle) == QColor(THEMES["light"][1][logic.DEADLINE_OVERDUE][0])
    assert dark.pixelColor(*middle) == QColor(THEMES["dark"][1][logic.DEADLINE_OVERDUE][0])


def test_the_chart_uses_the_lighter_palette_in_the_dark_theme(qapp):
    slices = [logic.Slice(i, f"קבוצה {i}", 10 - i, 10.0) for i in range(3)] + [logic.Slice(None, "לא מוגדר", 1, 1.0)]
    assert donut.slice_colors(slices) == [*donut.PALETTE[:3], donut.GREY]
    apply_theme(qapp, "dark")
    assert donut.slice_colors(slices) == [*donut.PALETTE_DARK[:3], donut.GREY]


# ------------------------------------------------------------------------------------------ remembering


def test_the_theme_is_remembered_in_the_app_settings():
    assert workspace.load_theme() == "light"  # nothing stored yet
    workspace.save_theme("dark")
    assert workspace.load_theme() == "dark"
    workspace.save_theme("light")
    assert workspace.load_theme() == "light"


@pytest.mark.parametrize("stored", ["blue", "", None, 3, ["dark"], {"dark": 1}, "DARK"])
def test_a_stored_value_that_is_not_a_theme_means_the_light_theme(stored):
    path = workspace._app_settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"theme": stored}), encoding="utf-8")
    assert workspace.load_theme() == "light"


def test_an_unreadable_settings_file_means_the_light_theme():
    path = workspace._app_settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json", encoding="utf-8")
    assert workspace.load_theme() == "light"
    workspace.save_theme("dark")  # and it can be written again
    assert workspace.load_theme() == "dark"


def test_the_theme_and_the_recent_workspaces_do_not_overwrite_each_other():
    workspace.add_recent("סביבה", r"C:\x\y")
    workspace.save_theme("dark")
    assert [r["path"] for r in workspace.load_recents()] == [r"C:\x\y"]
    workspace.add_recent("סביבה שנייה", r"C:\x\z")
    workspace.clear_recents()
    assert workspace.load_theme() == "dark" and workspace.load_recents() == []


def test_toggle_flips_applies_and_remembers(qapp):
    assert app.toggle_theme(qapp) == "dark"
    assert theme_name() == "dark" and workspace.load_theme() == "dark" and DARK["bg"] in qapp.styleSheet()
    assert app.toggle_theme(qapp) == "light"
    assert theme_name() == "light" and workspace.load_theme() == "light" and LIGHT["bg"] in qapp.styleSheet()


def test_configure_application_starts_in_the_given_theme(qapp):
    app.configure_application(qapp, "dark")
    assert theme_name() == "dark" and qapp.palette().window().color() == QColor(DARK["bg"])
    app.configure_application(qapp)  # the default
    assert theme_name() == "light"
    assert workspace.load_theme() == "light"  # configuring never writes the settings file


# ------------------------------------------------------------------------------------------ the main window


@pytest.fixture
def window(demo_ctx, qtbot):
    main = MainWindow(demo_ctx)
    main.resize(1366, 768)
    main.show()
    yield main
    main.close_workspace()


def card_dot_colors(page: DashboardPage) -> list[QColor]:
    return [card.findChild(donut.Dot)._color for card in page.cards.values()]


def switch_theme(window, qtbot) -> None:
    """Clicks the theme button and waits for the switch, which runs one turn of the event loop later."""
    before = theme_name()
    window.theme_button.click()
    qtbot.waitUntil(lambda: theme_name() != before, timeout=5000)


def test_the_sidebar_offers_the_theme_button_with_the_name_of_the_other_theme(window):
    assert window.theme_button.text() == "מצב כהה" and window.theme_button.isVisible()
    assert window.theme_button.toolTip()


def test_the_click_only_asks_for_the_switch_which_runs_a_turn_later(window, qtbot):
    window.theme_button.click()  # the switch deletes this very button: it must not run inside its click
    assert theme_name() == "light" and window.theme_button.text() == "מצב כהה"
    qtbot.waitUntil(lambda: theme_name() == "dark", timeout=5000)
    assert window.theme_button.text() == "מצב בהיר"


def test_the_old_pages_are_deleted_before_the_application_is_restyled(window, qtbot, monkeypatch):
    """Restyling polishes every live widget, so restyling with the old pages still alive costs seconds on a
    slow PC for widgets that die a moment later."""
    old_pages = [window.dashboard, window.tasks_page]
    alive_at_restyle = []
    toggle = main_window.toggle_theme

    def spy(application):
        alive_at_restyle.extend(shiboken6.isValid(page) for page in old_pages)
        return toggle(application)

    monkeypatch.setattr(main_window, "toggle_theme", spy)
    switch_theme(window, qtbot)
    assert alive_at_restyle == [False, False]
    assert window.dashboard not in old_pages and window.dashboard.isVisible()


def test_a_workspace_closed_before_the_switch_runs_is_not_rebuilt(demo_ws, qtbot):
    main = MainWindow(AppContext(demo_ws))  # not the fixtures: closing the window deletes its context
    main.show()
    with qtbot.capture_exceptions() as caught:
        main.theme_button.click()
        main.close_workspace()  # the zero timer of the switch is still waiting
        qtbot.wait(50)
    assert caught == [] and theme_name() == "light"


def test_the_button_switches_the_whole_window_and_back(window, qapp, qtbot):
    old_dashboard = window.dashboard
    switch_theme(window, qtbot)
    assert theme_name() == "dark" and workspace.load_theme() == "dark"
    assert window.theme_button.text() == "מצב בהיר"
    assert window.dashboard is not old_dashboard  # the pages were built again, in the new colours
    assert card_dot_colors(window.dashboard) == [
        QColor(DARK["blue"]), QColor(DEADLINE_COLORS[logic.DEADLINE_OK][0]), QColor(DARK["yellow"]),
        QColor(donut.GREY), QColor(DEADLINE_COLORS[logic.DEADLINE_SOON][0]),
        QColor(DEADLINE_COLORS[logic.DEADLINE_OVERDUE][0]),
    ]  # fmt: skip
    assert DARK["surface"] in window.styleSheet() and LIGHT["surface"] not in window.styleSheet()
    image = window.grab().toImage()
    assert image.pixelColor(image.width() // 2, 5).lightness() < 90  # the header is dark
    switch_theme(window, qtbot)
    assert theme_name() == "light" and workspace.load_theme() == "light" and window.theme_button.text() == "מצב כהה"
    assert LIGHT["surface"] in window.styleSheet()
    assert card_dot_colors(window.dashboard)[0] == QColor(LIGHT["blue"])
    assert window.grab().toImage().pixelColor(window.width() // 2, 5).lightness() > 200


@pytest.mark.parametrize("page", [0, 1, 2])
def test_a_switch_keeps_the_page_the_filters_and_the_data(window, demo_ctx, page, qtbot):
    window.show_page(page)
    demo_ctx.filters.set(text="ניסוי", month=5)
    rows_before = [t.id for t in logic.apply_filters(demo_ctx.tasks(), demo_ctx.filters.value)]
    switch_theme(window, qtbot)
    assert window.stack.currentIndex() == page and window._nav.checkedId() == page
    assert demo_ctx.filters.value == logic.Filters(text="ניסוי", month=5)
    assert window.search.text() == "ניסוי"
    assert [t.id for t in logic.apply_filters(demo_ctx.tasks(), demo_ctx.filters.value)] == rows_before
    assert window.isVisible() and demo_ctx.repo.workspace_name()  # the workspace is still open


def test_text_typed_a_moment_before_the_switch_is_not_lost_with_its_box(window, demo_ctx, qtbot):
    window.search.setText("אחראי")  # typed: sent after a pause of 250 ms, which the old box cannot wait for
    window.dashboard.filter_panel.title_edit.setText("ניסוי")
    assert window.search.pending() and demo_ctx.filters.value.text == ""
    switch_theme(window, qtbot)
    assert (demo_ctx.filters.value.text, demo_ctx.filters.value.title) == ("אחראי", "ניסוי")
    assert window.search.text() == "אחראי" and window.dashboard.filter_panel.title_edit.text() == "ניסוי"


def test_a_switch_before_the_settings_page_was_shown_does_not_build_it(window, qtbot):
    switch_theme(window, qtbot)
    assert window.settings_page is None and window.stack.count() == 2
    window.show_page(2)  # built now, in the new colours
    assert window.settings_page.isVisible() and window.stack.widget(2) is window.settings_page


def test_a_switch_on_the_settings_page_builds_a_new_one_in_the_new_theme(window, qtbot):
    window.show_page(2)
    old = window.settings_page
    switch_theme(window, qtbot)
    new = window.settings_page
    assert new is not old and not shiboken6.isValid(old)  # the old one was deleted, not kept hidden
    assert window.stack.count() == 3 and window.stack.widget(2) is new and new.isVisible()
    assert window.stack.currentIndex() == 2 and window._nav.checkedId() == 2


def test_the_rebuilt_window_still_works(window, demo_ctx, qtbot):
    switch_theme(window, qtbot)
    window.search.text_changed.emit("אחראי")  # the new search box is the one that is wired
    assert demo_ctx.filters.value.text == "אחראי"
    demo_ctx.filters.reset()
    assert window.search.text() == ""
    window.show_page(1)
    assert window.tasks_page.isVisible()
    shown = len(logic.apply_filters(demo_ctx.tasks(), logic.Filters()))
    demo_ctx.repo.save_task({"title": "משימה חדשה אחרי ההחלפה"}, [], [])
    qtbot.wait(50)  # the old pages are gone and the new ones are connected: nothing fails
    window.show_page(0)  # the hidden dashboard redraws when it is shown
    assert window.dashboard.cards["total"].value.text() == str(shown + 1)


def test_the_keyboard_focus_and_ctrl_f_work_after_a_switch(window, qtbot):
    window.activateWindow()
    switch_theme(window, qtbot)
    qtbot.waitUntil(lambda: window.theme_button.hasFocus(), timeout=2000)  # the keyboard user stays on the button
    ctrl_f = next(s for s in window.findChildren(QShortcut) if s.key().toString() == "Ctrl+F")
    ctrl_f.activated.emit()  # the shortcut looks the search box up when it is used, not when it is made
    assert window.search.hasFocus()


def test_every_page_of_the_main_window_has_no_leftover_light_colours_in_the_dark_theme(window, qtbot):
    switch_theme(window, qtbot)
    for index in range(3):  # not stack.count(): the settings page does not exist before it is first shown
        window.show_page(index)
        for widget in window.stack.currentWidget().findChildren(QWidget):
            assert "#FFFFFF" not in widget.styleSheet().upper(), (index, widget)


# ------------------------------------------------------------------------------------------ the launcher


@pytest.fixture
def launcher(qtbot):
    window = LauncherWindow()
    qtbot.addWidget(window)
    window.show()
    return window


def tile_ink(tile) -> int:
    image = tile.icon().pixmap(24, 24).toImage()
    return next(image.pixelColor(x, y).rgb() & 0xFFFFFF for x in range(image.width()) for y in range(image.height())
                if image.pixelColor(x, y).alpha() > 200)  # fmt: skip


def test_the_launcher_has_the_theme_button_and_it_switches_and_remembers(launcher):
    assert launcher.theme_button.text() == "מצב כהה"
    light_ink = tile_ink(launcher.create_button)
    launcher.theme_button.click()
    assert theme_name() == "dark" and workspace.load_theme() == "dark"
    assert launcher.theme_button.text() == "מצב בהיר"
    assert tile_ink(launcher.create_button) != light_ink  # the icons were drawn again
    assert tile_ink(launcher.create_button) == QColor(DARK["accent"]).rgb() & 0xFFFFFF
    assert launcher.grab().toImage().pixelColor(5, 5).lightness() < 90
    launcher.theme_button.click()
    assert theme_name() == "light" and launcher.theme_button.text() == "מצב כהה"
    assert tile_ink(launcher.open_button) == QColor(LIGHT["accent"]).rgb() & 0xFFFFFF


def test_the_launcher_catches_up_when_the_theme_was_switched_in_a_workspace_window(launcher, qapp):
    launcher.hide()
    app.toggle_theme(qapp)  # what the button of the main window does
    launcher.show()
    assert launcher.theme_button.text() == "מצב בהיר"
    assert tile_ink(launcher.create_button) == QColor(DARK["accent"]).rgb() & 0xFFFFFF


def test_the_recent_list_keeps_its_entries_and_selection_through_a_switch(launcher, tmp_path):
    first = workspace.create_workspace(str(tmp_path), "ראשונה")
    first.close()
    workspace.add_recent("ראשונה", str(first.folder))
    workspace.add_recent("שנייה", str(tmp_path / "second"))
    launcher.reload_recents()
    launcher.recent_list.setCurrentRow(1)
    launcher.theme_button.click()
    assert launcher.recent_list.count() == 2 and launcher.recent_list.currentRow() == 1
    assert not launcher.empty_label.isVisible()


def test_the_launcher_starts_in_the_remembered_theme_without_asking_the_disk_about_workspaces(qapp, qtbot):
    workspace.save_theme("dark")
    apply_theme(qapp, workspace.load_theme())
    window = LauncherWindow()
    qtbot.addWidget(window)
    window.show()
    assert window.theme_button.text() == "מצב בהיר"
    assert tile_ink(window.create_button) == QColor(DARK["accent"]).rgb() & 0xFFFFFF
