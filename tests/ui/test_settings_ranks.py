"""The settings section "דרגות נותני משימה" (manager_ist/ui/settings_ranks.py), driven like a user: type a number
in the box of a person, press Enter or leave the box; then look at the repository and at the urgent list."""

from __future__ import annotations

from datetime import date

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QAccessible
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QLineEdit

from manager_ist import logic
from manager_ist.repo import MAX_RANK
from manager_ist.ui import settings_page
from manager_ist.ui.settings_page import SettingsPage
from manager_ist.ui.settings_ranks import NO_PEOPLE, RULE_OFF, RULE_ON, RanksSection

TITLE = "דרגות נותני משימה"
TODAY = date(2026, 6, 15)


@pytest.fixture
def page(ctx, qtbot):
    page = SettingsPage(ctx)
    qtbot.addWidget(page)
    page.resize(890, 615)  # the page at the smallest window
    page.show()
    return page


def settle(qtbot):
    qtbot.wait(5)


def open_ranks(page, qtbot) -> RanksSection:
    """Opens the section once the page has taken in what the test changed in the repository."""
    settle(qtbot)
    titles = [title for title, _icon, _hint in settings_page.SECTIONS]
    page.sections.setCurrentRow(titles.index(TITLE))
    assert page.stack.currentWidget() is page.ranks
    return page.ranks


def shown(section) -> dict[str, str]:
    """name -> the text of the rank box in his row."""
    table = section.table
    return {table.item(row, 0).text(): table.cellWidget(row, 1).text() for row in range(table.rowCount())}


def box_of(section, name) -> QLineEdit:
    for row in range(section.table.rowCount()):
        if section.table.item(row, 0).text() == name:
            return section.table.cellWidget(row, 1)
    raise AssertionError(name)


def enter(box: QLineEdit, text: str) -> None:
    """Types `text` into the box in place of what is there and presses Enter."""
    box.setFocus()
    box.selectAll()
    if text:
        QTest.keyClicks(box, text)
    else:
        QTest.keyClick(box, Qt.Key.Key_Delete)
    QTest.keyClick(box, Qt.Key.Key_Return)


def ranks_in_repo(repo) -> dict[str, int | None]:
    return {p["name"]: p["issuer_rank"] for p in repo.list_people()}


# ------------------------------------------------------------------------------------------------ the page


def test_the_section_follows_the_priorities_and_is_found_by_its_title(page, qtbot):
    titles = [title for title, _icon, _hint in settings_page.SECTIONS]
    assert titles.index(TITLE) == titles.index("סדרי עדיפויות") + 1
    assert titles.index("משימות להיום") == titles.index(TITLE) + 1  # the window of today follows the ranks
    assert titles.index("כללי דחיפות") == titles.index(TITLE) + 2
    section = open_ranks(page, qtbot)
    assert page.title_label.text() == TITLE and "1 היא הבכירה ביותר" in page.hint_label.text()
    assert section.table.accessibleName() == TITLE


def test_every_active_person_is_listed_alphabetically_with_his_rank(ctx, page, qtbot):
    repo = ctx.repo
    for name in ("נועם", "אבי", "דנה"):
        repo.add_person(name)
    repo.set_issuer_rank(next(p["id"] for p in repo.list_people() if p["name"] == "דנה"), 2)
    gone = repo.add_person("בארכיון")
    repo.set_person_archived(gone, True)
    section = open_ranks(page, qtbot)
    assert list(shown(section).items()) == [("אבי", ""), ("דנה", "2"), ("נועם", "")]  # the archived one is not listed
    assert section.table.horizontalHeaderItem(0).text() == "שם" and section.table.horizontalHeaderItem(1).text() == "דרגה"
    assert [section.table.cellWidget(row, 1).placeholderText() for row in range(3)] == ["ללא"] * 3  # empty = no rank


def test_without_people_the_section_says_so(page, qtbot):
    section = open_ranks(page, qtbot)
    assert section.table.rowCount() == 0 and section.note.text() == NO_PEOPLE


def test_the_boxes_have_an_accessible_name_with_the_person(ctx, page, qtbot):
    ctx.repo.add_person("דנה לוי")
    section = open_ranks(page, qtbot)
    name = QAccessible.queryAccessibleInterface(box_of(section, "דנה לוי")).text(QAccessible.Text.Name)
    assert name == "דרגה של דנה לוי"


# ------------------------------------------------------------------------------------------------ editing


def test_typing_a_number_and_pressing_enter_saves_the_rank(ctx, page, qtbot):
    dana = ctx.repo.add_person("דנה")
    section = open_ranks(page, qtbot)
    enter(box_of(section, "דנה"), "3")
    settle(qtbot)
    assert ranks_in_repo(ctx.repo) == {"דנה": 3}
    assert ctx.tasks() == [] and ctx.repo.list_people()[0]["id"] == dana
    assert shown(section) == {"דנה": "3"} and section.error.isHidden()


def test_leaving_the_box_saves_the_rank_too(ctx, page, qtbot):
    ctx.repo.add_person("דנה")
    ctx.repo.add_person("נועם")
    section = open_ranks(page, qtbot)
    box = box_of(section, "דנה")
    box.setFocus()
    QTest.keyClicks(box, "12")
    box_of(section, "נועם").setFocus()  # Tab to the next row
    settle(qtbot)
    assert ranks_in_repo(ctx.repo) == {"דנה": 12, "נועם": None}


def test_emptying_the_box_removes_the_rank(ctx, page, qtbot):
    person = ctx.repo.add_person("דנה")
    ctx.repo.set_issuer_rank(person, 4)
    section = open_ranks(page, qtbot)
    assert shown(section) == {"דנה": "4"}
    enter(box_of(section, "דנה"), "")
    settle(qtbot)
    assert ranks_in_repo(ctx.repo) == {"דנה": None} and shown(section) == {"דנה": ""}


def test_two_people_may_share_a_rank(ctx, page, qtbot):
    ctx.repo.add_person("דנה")
    ctx.repo.add_person("נועם")
    section = open_ranks(page, qtbot)
    enter(box_of(section, "דנה"), "1")
    settle(qtbot)
    enter(box_of(section, "נועם"), "1")
    settle(qtbot)
    assert ranks_in_repo(ctx.repo) == {"דנה": 1, "נועם": 1}


def test_the_box_takes_digits_only_and_at_most_the_width_of_the_highest_rank(ctx, page, qtbot):
    ctx.repo.add_person("דנה")
    box = box_of(open_ranks(page, qtbot), "דנה")
    box.setFocus()
    QTest.keyClicks(box, "a-1b2.3c4")
    assert box.text() == "123" and len(str(MAX_RANK)) == 3  # nothing but digits, no more than three


def test_a_rank_the_repository_refuses_is_shown_and_the_box_goes_back(ctx, page, qtbot):
    person = ctx.repo.add_person("דנה")
    ctx.repo.set_issuer_rank(person, 2)
    section = open_ranks(page, qtbot)
    enter(box_of(section, "דנה"), "0")
    settle(qtbot)
    assert not section.error.isHidden() and str(MAX_RANK) in section.error.text()
    assert ranks_in_repo(ctx.repo) == {"דנה": 2} and shown(section) == {"דנה": "2"}  # nothing changed
    enter(box_of(section, "דנה"), "5")  # the next good edit clears the message
    settle(qtbot)
    assert section.error.isHidden() and ranks_in_repo(ctx.repo) == {"דנה": 5}


def test_passing_through_a_box_changes_nothing(ctx, page, qtbot):
    person = ctx.repo.add_person("דנה")
    ctx.repo.set_issuer_rank(person, 2)
    section = open_ranks(page, qtbot)
    ctx.repo.dirty = False
    changes = []
    ctx.repo.on_change = lambda: changes.append(1)
    box = box_of(section, "דנה")
    box.setFocus()
    QTest.keyClick(box, Qt.Key.Key_Return)  # Enter without a change
    box.editingFinished.emit()
    settle(qtbot)
    assert changes == [] and not ctx.repo.dirty  # no write: the workbook is not marked as out of date


def test_a_number_written_with_zeros_is_shown_as_the_number(ctx, page, qtbot):
    ctx.repo.add_person("דנה")
    section = open_ranks(page, qtbot)
    enter(box_of(section, "דנה"), "007")
    settle(qtbot)
    assert ranks_in_repo(ctx.repo) == {"דנה": 7} and shown(section) == {"דנה": "7"}
    enter(box_of(section, "דנה"), "0007")  # the same rank again: nothing to save, the box shows the number
    settle(qtbot)
    assert shown(section) == {"דנה": "7"}


def test_saving_a_rank_does_not_rebuild_the_rows_so_tab_goes_on_to_the_next_box(ctx, page, qtbot):
    for name in ("אבי", "בני", "גלית"):
        ctx.repo.add_person(name)
    section = open_ranks(page, qtbot)
    before = dict(section.boxes)
    enter(box_of(section, "אבי"), "1")
    settle(qtbot)
    assert ranks_in_repo(ctx.repo)["אבי"] == 1
    assert all(section.boxes[person] is box for person, box in before.items())  # the same widgets: focus is kept


def test_the_rows_follow_people_added_renamed_or_archived_elsewhere(ctx, page, qtbot):
    repo = ctx.repo
    section = open_ranks(page, qtbot)
    dana = repo.add_person("דנה")
    repo.set_issuer_rank(dana, 3)
    settle(qtbot)
    assert shown(section) == {"דנה": "3"}
    repo.update_person(dana, "דנה לוי")
    repo.add_person("אבי")
    settle(qtbot)
    assert shown(section) == {"אבי": "", "דנה לוי": "3"}
    repo.set_person_archived(dana, True)
    settle(qtbot)
    assert shown(section) == {"אבי": ""}


def test_the_rank_set_in_the_section_changes_the_urgent_list_of_a_new_workspace(ctx, page, qtbot):
    repo = ctx.repo
    senior, junior = repo.add_person("בכיר"), repo.add_person("זוטר")
    first = repo.save_task({"title": "מזוטר", "issuer_id": junior, "current_due": "2026-06-16"}, [], [])
    second = repo.save_task({"title": "מבכיר", "issuer_id": senior, "current_due": "2026-06-30"}, [], [])
    ctx.set_today(TODAY)
    urgent = lambda: [r.id for r in logic.urgent_tasks(ctx.tasks(), repo.urgency_rules())]  # noqa: E731
    assert urgent() == [first, second]  # nobody has a rank yet: the deadline decides
    section = open_ranks(page, qtbot)
    enter(box_of(section, "בכיר"), "1")
    settle(qtbot)
    enter(box_of(section, "זוטר"), "2")
    settle(qtbot)
    assert urgent() == [second, first]  # the rank comes before the deadline


# ------------------------------------------------------------------------------------------------ the rule


def test_the_note_says_whether_the_urgent_list_uses_the_rank(ctx, page, qtbot):
    repo = ctx.repo
    repo.add_person("דנה")
    section = open_ranks(page, qtbot)
    assert section.note.text() == RULE_ON  # a new workspace has the rule
    repo.set_urgency_rules(["overdue", "priority", "days_left"])  # what an older workspace has
    settle(qtbot)
    assert section.note.text() == RULE_OFF and "כללי דחיפות" in RULE_OFF
    repo.set_urgency_rules(["issuer_rank"])
    settle(qtbot)
    assert section.note.text() == RULE_ON


def test_an_older_workspace_is_offered_the_rule_unchecked_and_can_switch_it_on(ctx, page, qtbot):
    repo = ctx.repo
    repo.add_person("דנה")
    repo.set_urgency_rules(["overdue", "priority", "overdue_days", "days_left"])  # as stored before the rank existed
    settle(qtbot)
    urgency = page.urgency
    keys = [urgency.rules.item(i).data(Qt.ItemDataRole.UserRole) for i in range(urgency.rules.count())]
    assert keys == ["overdue", "priority", "overdue_days", "days_left", "issuer_rank", "created", "status"]
    item = urgency.rules.item(keys.index("issuer_rank"))
    assert item.checkState() == Qt.CheckState.Unchecked and "דרגת נותן המשימה" in item.text()
    item.setCheckState(Qt.CheckState.Checked)
    settle(qtbot)
    assert repo.urgency_rules() == ["overdue", "priority", "overdue_days", "days_left", "issuer_rank"]  # the last rule
    assert page.ranks.note.text() == RULE_ON
