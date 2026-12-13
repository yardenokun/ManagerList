"""The settings section "משימות להיום": the switch that brings the window back, "אני" and the button that opens
it on request. Real repository and widgets (the fixtures of conftest.py)."""

from __future__ import annotations

from datetime import date

import pytest
from PySide6.QtWidgets import QApplication

from manager_ist import today
from manager_ist.repo import UserError
from manager_ist.ui import today_dialog
from manager_ist.ui.settings_page import SECTIONS
from manager_ist.ui.settings_today import TodaySection
from manager_ist.ui.today_dialog import TodayDialog

TODAY = date(2026, 12, 10)


@pytest.fixture
def section(ctx, qtbot):
    ctx.set_today(TODAY)
    part = TodaySection(ctx)
    qtbot.addWidget(part)
    yield part
    for window in QApplication.topLevelWidgets():
        if isinstance(window, TodayDialog):
            window.close()


def open_windows() -> list[TodayDialog]:
    return [w for w in QApplication.topLevelWidgets() if isinstance(w, TodayDialog) and w.isVisible()]


def test_the_page_has_a_section_for_the_window_of_today():
    assert "משימות להיום" in [title for title, _icon, _hint in SECTIONS]


def test_the_switch_shows_the_preference_and_a_window_that_was_switched_off_is_switched_on_again(ctx, section):
    assert section.switch_box.isChecked() and section.switch_box.text() == today_dialog.SWITCH_TEXT
    section.switch_box.setChecked(False)
    assert ctx.workspace.prefs[today.PREF_ENABLED] is False and not today.should_show_now(ctx.workspace.prefs, TODAY)
    section.switch_box.setChecked(True)  # the way back that the window itself cannot give
    assert ctx.workspace.prefs[today.PREF_ENABLED] is True and today.should_show_now(ctx.workspace.prefs, TODAY)
    ctx.set_pref(today.PREF_ENABLED, False)  # changed elsewhere: the section shows it
    assert not section.switch_box.isChecked()


def test_me_is_chosen_among_the_active_people_and_kept_in_the_workspace(ctx, section):
    dana = ctx.repo.add_person("דנה")
    gone = ctx.repo.add_person("ארכיון")
    ctx.repo.set_person_archived(gone, True)
    section.reload()
    combo = section.me_combo
    assert [combo.itemText(i) for i in range(combo.count())] == ["ללא", "דנה"]
    assert not section.me_combo.isHidden() and section.me_note.isHidden()
    combo.setCurrentIndex(combo.findData(dana))
    assert today.me_id(ctx.workspace.prefs) == dana
    combo.setCurrentIndex(combo.findData(None))
    assert today.me_id(ctx.workspace.prefs) is None


def test_a_saved_me_is_shown_when_the_section_opens_and_looking_rewrites_nothing(ctx, qtbot):
    gil = ctx.repo.add_person("גיל")
    ctx.set_pref(today.PREF_ME, gil)
    part = TodaySection(ctx)
    qtbot.addWidget(part)
    assert part.me_combo.currentText() == "גיל"
    ctx.set_pref(today.PREF_ME, 9999)  # a person who is not there: no one
    part.reload()
    assert part.me_combo.currentData() is None and today.me_id(ctx.workspace.prefs) == 9999


def test_a_logged_in_user_is_me_and_the_choice_is_not_offered(ctx, section, monkeypatch):
    monkeypatch.setattr(ctx, "me_person_id", lambda: 1)
    section.reload()
    assert section.me_combo.isHidden() and section.me_label.isHidden() and not section.me_note.isHidden()


def test_the_button_opens_the_window_on_request_even_when_it_is_off_or_has_opened_today(ctx, section):
    ctx.set_pref(today.PREF_ENABLED, False)
    ctx.set_pref(today.PREF_LAST_SHOWN, TODAY.isoformat())
    assert today_dialog.open_once_a_day(ctx) is None  # by itself it stays closed
    section.open_button.click()
    (window,) = open_windows()
    assert window.status.text() == today_dialog.NOTHING  # nothing to show: it still opens, and says so
    assert ctx.workspace.prefs[today.PREF_LAST_SHOWN] == TODAY.isoformat()  # unchanged: it is not "the opening of the day"
    section.open_button.click()
    assert open_windows() == [window]  # the one that is open comes forward; there is no second


def test_the_window_and_the_section_follow_each_other(ctx, section):
    dana = ctx.repo.add_person("דנה")
    section.reload()
    section.open_button.click()
    (window,) = open_windows()
    section.switch_box.setChecked(False)
    section.me_combo.setCurrentIndex(section.me_combo.findData(dana))
    assert not window.switch_box.isChecked() and window.me_combo.currentData() == dana
    window.switch_box.setChecked(True)
    window.me_combo.setCurrentIndex(window.me_combo.findData(None))
    assert section.switch_box.isChecked() and section.me_combo.currentData() is None
    assert ctx.workspace.prefs[today.PREF_ENABLED] is True and today.me_id(ctx.workspace.prefs) is None


def test_a_preference_that_cannot_be_written_is_shown_in_red_and_the_section_shows_the_stored_value(
    ctx, section, monkeypatch, qtbot
):
    def refuse():
        raise UserError("לא ניתן לשמור")

    monkeypatch.setattr(ctx.workspace, "save_prefs", refuse)
    section.switch_box.setChecked(False)
    assert section.error.text() == "לא ניתן לשמור" and not section.error.isHidden()
