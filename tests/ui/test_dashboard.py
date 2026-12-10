"""DashboardPage on the fictional demo workspace (about 80 tasks) and on an empty one.

Every number on the page must equal what the saved tasks say, and the cards, the donut, the urgent list and the
table must always describe the same filtered rows. Dialogs are patched by tests/ui/conftest.py.
"""

from __future__ import annotations

import json
import math
import re
import time
from collections import Counter
from datetime import date, timedelta

import pytest
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QAbstractButton, QAbstractSpinBox, QApplication, QComboBox, QLabel, QWidget

from researchmanager import logic
from researchmanager.repo import UserError
from researchmanager.ui import dashboard
from researchmanager.ui.context import AppContext
from researchmanager.ui.dashboard import CARDS, URGENT_EMPTY, DashboardPage
from researchmanager.ui.donut import ElidedLabel, clickable, count_text, slice_edges, tooltip_text

FIELDS = [key for key, *_ in CARDS]  # total, done, in_progress, not_started, soon, overdue


def settle(qtbot, page: DashboardPage) -> None:
    """Waits until the coalesced redraws (zero-delay timers of the context and of the page) have all run."""
    qtbot.waitUntil(lambda: not page.ctx._soon.isActive() and not page._pending.isActive(), timeout=5000)


def make_page(ctx, qtbot, width: int = 1366, height: int = 768) -> DashboardPage:
    page = DashboardPage(ctx)
    qtbot.addWidget(page)
    page.resize(width, height)
    page.show()
    qtbot.waitExposed(page)
    return page


@pytest.fixture
def page(demo_ctx, qtbot) -> DashboardPage:
    return make_page(demo_ctx, qtbot)


@pytest.fixture
def empty_page(ctx, qtbot) -> DashboardPage:
    return make_page(ctx, qtbot)


@pytest.fixture
def opened(monkeypatch, demo_ctx) -> list[int]:
    """Replaces the task dialog: records the task numbers that were asked for."""
    calls: list[int] = []
    monkeypatch.setattr(
        demo_ctx, "edit_task", lambda task_id=None, parent=None: calls.append(task_id) or False
    )
    return calls


def numbers(page: DashboardPage) -> dict[str, str]:
    return {key: card.value.text() for key, card in page.cards.items()}


def group_by(page: DashboardPage, key: str) -> None:
    page.group_combo.setCurrentIndex(page.group_combo.findData(key))


def urgent_ids(page: DashboardPage) -> list[int]:
    return [item.task_id for item in page.urgent_items]


def slices_of(page: DashboardPage) -> list[tuple]:
    return [(s.label, s.count) for s in page.donut.ring.slices]


def assert_consistent(page: DashboardPage, ctx: AppContext) -> None:
    """Cards, donut, urgent list, table and count all show the rows of ctx.filtered(), computed by logic.py."""
    rows = ctx.filtered()
    summary = logic.summarize(rows)
    for key in FIELDS:
        assert page.cards[key].value.text() == str(getattr(summary, key)), key
    rate = summary.completion_rate
    assert page.cards["rate"].value.text() == ("—" if rate is None else f"{rate:.0f}%")
    expected = logic.distribution(rows, page.group_combo.currentData())
    assert [(s.key, s.count) for s in page.donut.ring.slices] == [(s.key, s.count) for s in expected]
    assert page.donut.ring.total == len(rows) == sum(s.count for s in page.donut.ring.slices)
    urgent = logic.urgent_tasks(rows, ctx.repo.urgency_rules(), ctx.repo.urgent_limit())
    assert urgent_ids(page) == [r.id for r in urgent]
    assert page.table.model().rowCount() == len(rows)
    assert page.count_label.text() == count_text(len(rows))


def departments_with_tasks(ctx: AppContext) -> list[int]:
    counts = Counter(r.department_id for r in ctx.filtered() if r.department_id is not None)
    return [dep for dep, _n in counts.most_common()]


# ------------------------------------------------------------------------------------------------ the numbers


SQL = {
    "total": "SELECT COUNT(*) FROM task WHERE archived_at IS NULL",
    "done": "SELECT COUNT(*) FROM task JOIN status ON status.id = task.status_id "
    "WHERE task.archived_at IS NULL AND status.kind = 'done'",
    "in_progress": "SELECT COUNT(*) FROM task JOIN status ON status.id = task.status_id "
    "WHERE task.archived_at IS NULL AND status.kind IN ('in_progress', 'waiting', 'blocked')",
    "not_started": "SELECT COUNT(*) FROM task JOIN status ON status.id = task.status_id "
    "WHERE task.archived_at IS NULL AND status.kind = 'not_started'",
    "soon": "SELECT COUNT(*) FROM task JOIN status ON status.id = task.status_id "
    "WHERE task.archived_at IS NULL AND status.kind NOT IN ('done', 'cancelled') "
    "AND task.current_due BETWEEN ? AND ?",
    "overdue": "SELECT COUNT(*) FROM task JOIN status ON status.id = task.status_id "
    "WHERE task.archived_at IS NULL AND status.kind NOT IN ('done', 'cancelled') AND task.current_due < ?",
}


def test_cards_show_what_the_saved_tasks_say(page, demo_ctx):
    """The numbers are checked against SQL written independently of logic.py."""
    conn, today = demo_ctx.workspace.conn, demo_ctx.today()
    params = {
        "soon": (today.isoformat(), (today + timedelta(days=demo_ctx.repo.warn_days())).isoformat()),
        "overdue": (today.isoformat(),),
    }
    shown = numbers(page)
    for key, sql in SQL.items():
        assert shown[key] == str(conn.execute(sql, params.get(key, ())).fetchone()[0]), key
    cancelled = conn.execute(
        "SELECT COUNT(*) FROM task JOIN status ON status.id = task.status_id "
        "WHERE task.archived_at IS NULL AND status.kind = 'cancelled'"
    ).fetchone()[0]
    rate = 100 * int(shown["done"]) / (int(shown["total"]) - cancelled)
    assert shown["rate"] == f"{rate:.0f}%" and page.rate_bar.value() == round(rate)
    assert int(shown["total"]) > 50  # the demo is big enough to make the checks meaningful


@pytest.mark.parametrize(
    ("rate", "shown"),
    [(0.0, 0), (22.4, 22), (22.5, 23), (50.0, 50), (99.4, 99), (99.5, 99), (99.99, 99), (100.0, 100)],
)
def test_the_completion_rate_is_whole_percent_and_never_100_while_tasks_remain(rate, shown):
    assert dashboard._rate_percent(rate) == shown


def test_the_page_shows_the_seven_cards_with_their_labels_in_order(page):
    labels = [card.label for card in page.cards.values()]
    assert labels == ["סך המשימות", "הושלמו", "בתהליך", "טרם החלו", "מועד יעד קרוב", "באיחור", "שיעור השלמה"]
    assert dashboard.RATE_NOTE == "ללא משימות שבוטלו"
    assert any(label.text() == dashboard.RATE_NOTE for label in page.cards["rate"].findChildren(QLabel))
    assert page.cards["total"].accessibleName() == f"סך המשימות: {numbers(page)['total']}"


def test_execution_status_and_deadline_state_are_separate(page, demo_ctx):
    rows = demo_ctx.filtered()
    late_in_progress = [
        r for r in rows if r.deadline == logic.DEADLINE_OVERDUE and r.status_kind == "in_progress"
    ]
    assert late_in_progress  # the demo has tasks that are both in progress and overdue
    shown = numbers(page)
    # they are counted in both cards: the status cards add up to the total, the overdue card overlaps them
    assert int(shown["done"]) + int(shown["in_progress"]) + int(shown["not_started"]) + sum(
        1 for r in rows if r.status_kind == "cancelled"
    ) == int(shown["total"])
    assert int(shown["in_progress"]) >= len(late_in_progress) and int(shown["overdue"]) >= len(
        late_in_progress
    )
    for key in ("in_progress", "overdue"):
        tip = page.cards[key].toolTip()
        assert "״בתהליך״" in tip and "״באיחור״" in tip and "בנפרד" in tip


def test_closed_tasks_are_never_overdue_or_soon(page, demo_ctx):
    today = demo_ctx.today().isoformat()
    rows = demo_ctx.filtered()
    closed_in_the_past = [
        r for r in rows if r.status_kind in logic.CLOSED_KINDS and (r.current_due or "9") < today
    ]
    assert closed_in_the_past  # the demo has finished tasks whose due date has passed ...
    open_in_the_past = [r for r in rows if r.is_open and (r.current_due or "9") < today]
    assert numbers(page)["overdue"] == str(len(open_in_the_past))  # ... they are not counted as overdue


def test_filter_change_updates_cards_donut_urgent_list_and_table_together(page, demo_ctx, qtbot):
    assert_consistent(page, demo_ctx)
    everything = numbers(page)
    dep = departments_with_tasks(demo_ctx)[0]
    kinds = {s["kind"]: s["id"] for s in demo_ctx.repo.list_items("status")}
    steps = [
        {"department_id": dep},
        {"status_id": kinds["in_progress"]},
        {"priority_id": demo_ctx.repo.list_items("priority")[0]["id"]},
        {"year": date.today().year, "month": date.today().month},
        {"text": "מדידת"},
        {"department_id": None, "status_id": None},
    ]
    for change in steps:
        demo_ctx.filters.set(**change)
        settle(qtbot, page)
        assert_consistent(page, demo_ctx)
    demo_ctx.filters.reset()
    settle(qtbot, page)
    assert numbers(page) == everything
    assert_consistent(page, demo_ctx)


def test_a_department_filter_is_counted_from_the_database(page, demo_ctx, qtbot):
    dep = departments_with_tasks(demo_ctx)[0]
    demo_ctx.filters.set(department_id=dep)
    settle(qtbot, page)
    expected = demo_ctx.workspace.conn.execute(
        "SELECT COUNT(*) FROM task WHERE archived_at IS NULL AND department_id = ?", (dep,)
    ).fetchone()[0]
    assert (
        numbers(page)["total"]
        == str(expected)
        == str(page.donut.ring.total)
        == str(page.table.model().rowCount())
    )
    assert page.count_label.text() == count_text(expected)
    assert 0 < expected < 76


def with_niqqud(text: str) -> str:
    """The text with a vowel sign (qamats) after every letter."""
    return "".join(ch if ch == " " else ch + "\u05b8" for ch in text)


def test_search_text_with_niqqud_and_final_letters_gives_the_same_rows(page, demo_ctx, qtbot):
    plain = [r.id for r in logic.apply_filters(demo_ctx.tasks(), logic.Filters(text="בשולחן האופטי"))]
    assert plain
    for text in ("בשולחן האופטי", with_niqqud("בשולחן האופטי"), "בשולחנ האופטי", "בשולחנ  האופטי "):
        demo_ctx.filters.set(text=text)
        settle(qtbot, page)
        assert sorted(r.id for r in demo_ctx.filtered()) == sorted(plain), text
        assert numbers(page)["total"] == str(len(plain))
        assert_consistent(page, demo_ctx)


def test_a_filter_that_matches_nothing_gives_zeros_and_friendly_empty_states(page, demo_ctx, qtbot):
    demo_ctx.filters.set(text="אאאאאאאאא")
    settle(qtbot, page)
    assert_consistent(page, demo_ctx)
    assert [numbers(page)[k] for k in FIELDS] == ["0"] * 6 and numbers(page)["rate"] == "—"
    assert page.rate_bar.value() == 0
    assert page.donut.ring.slices == [] and page.donut.rows == []
    assert (
        page.urgent_items == []
        and not page.urgent_empty.isHidden()
        and page.urgent_empty.text() == URGENT_EMPTY
    )
    assert page.urgent_scroll.isHidden()
    assert not page.table.empty_label.isHidden()
    assert page.count_label.text() == "0 משימות"


# ------------------------------------------------------------------------------------------------ distribution


def test_the_grouping_selector_lists_the_eleven_groupings_and_starts_on_department(page):
    combo = page.group_combo
    assert [combo.itemText(i) for i in range(combo.count())] == [
        label for label, _id, _name in logic.GROUPINGS.values()
    ]
    assert combo.count() == 11
    assert combo.currentText() == "מחלקה" and combo.currentData() == "department"
    assert combo.accessibleName() == "התפלגות לפי"


def test_every_grouping_counts_each_task_once(page, demo_ctx):
    total = len(demo_ctx.filtered())
    for key in logic.GROUPINGS:
        group_by(page, key)
        assert page.donut.ring.total == total == sum(s.count for s in page.donut.ring.slices), key
        assert sum(s.percent for s in page.donut.ring.slices) == pytest.approx(100.0), key
        assert len(page.donut.rows) == len(page.donut.ring.slices) <= 10
        assert_consistent(page, demo_ctx)


def test_changing_the_grouping_does_not_change_the_filters(page, demo_ctx, qtbot):
    demo_ctx.filters.set(department_id=departments_with_tasks(demo_ctx)[0], year=date.today().year)
    settle(qtbot, page)
    before = demo_ctx.filters.value.copy()
    cards = numbers(page)
    for key in ("responsible", "status", "priority", "branch"):
        group_by(page, key)
        assert demo_ctx.filters.value == before
        assert numbers(page) == cards  # the cards follow the filters only
        assert page.filter_panel.combos["department_id"].currentData() == before.department_id
    demo_ctx.filters.reset()
    settle(qtbot, page)
    assert page.group_combo.currentData() == "branch"  # and the filters do not change the grouping


def test_department_filter_with_distribution_by_person(page, demo_ctx, qtbot):
    """The example of the spec: filter to one department, look at the tasks per person inside it."""
    dep = departments_with_tasks(demo_ctx)[0]
    demo_ctx.filters.set(department_id=dep)
    group_by(page, "responsible")
    settle(qtbot, page)
    rows = [r for r in demo_ctx.tasks() if not r.archived and r.department_id == dep]
    expected = Counter(r.responsible_name or logic.UNASSIGNED_LABEL for r in rows)
    assert dict(slices_of(page)) == dict(expected)
    assert page.donut.ring.total == len(rows)
    people_of_department = {
        p["name"] for p in demo_ctx.repo.list_people(include_archived=True) if p["department_id"] == dep
    }
    assert {label for label, _n in slices_of(page)} <= people_of_department | {logic.UNASSIGNED_LABEL}
    assert demo_ctx.filters.value.department_id == dep and demo_ctx.filters.value.responsible_id is None
    # the same tasks grouped by status: nothing is counted twice, the total stays
    group_by(page, "status")
    assert page.donut.ring.total == len(rows)


def test_each_task_with_collaborators_is_counted_once_in_the_person_distribution(page, demo_ctx):
    conn = demo_ctx.workspace.conn
    assert conn.execute("SELECT COUNT(*) FROM task_person").fetchone()[0] > 0  # the demo has collaborators
    group_by(page, "responsible")
    assert page.donut.ring.total == sum(s.count for s in page.donut.ring.slices) == len(demo_ctx.filtered())


def test_the_grouping_is_remembered_in_the_workspace_preferences(page, demo_ctx):
    group_by(page, "responsible")
    assert demo_ctx.workspace.prefs["group_by"] == "responsible"
    saved = json.loads((demo_ctx.workspace.folder / "workspace.json").read_text(encoding="utf-8"))
    assert saved["group_by"] == "responsible"
    again = DashboardPage(demo_ctx)
    assert again.group_combo.currentData() == "responsible"
    assert [(s.key, s.count) for s in again.donut.ring.slices] == [
        (s.key, s.count) for s in page.donut.ring.slices
    ]
    again.deleteLater()


def test_an_unknown_remembered_grouping_falls_back_to_department(demo_ctx):
    demo_ctx.workspace.prefs["group_by"] = "something-removed"
    page = DashboardPage(demo_ctx)
    assert page.group_combo.currentData() == "department"
    page.deleteLater()


def test_a_preferences_file_that_cannot_be_saved_is_reported_but_the_chart_still_changes(
    page, demo_ctx, dialogs, monkeypatch
):
    def refuse():
        raise UserError("לא ניתן לשמור את העדפות סביבת העבודה")

    monkeypatch.setattr(demo_ctx.workspace, "save_prefs", refuse)
    dialogs.expect("error")
    group_by(page, "priority")
    assert dialogs.texts("error") == ["לא ניתן לשמור את העדפות סביבת העבודה"]
    assert page.donut.ring.total == len(demo_ctx.filtered())
    assert {s.label for s in page.donut.ring.slices} <= {
        p["name"] for p in demo_ctx.repo.list_items("priority")
    } | {logic.UNASSIGNED_LABEL}


def test_legend_rows_say_label_count_and_percent_in_hebrew(page):
    for row, piece in zip(page.donut.rows, page.donut.ring.slices, strict=True):
        assert row.accessibleName() == tooltip_text(piece)
        assert re.fullmatch(r".+: (משימה אחת|\d+ משימות) \(\d+(\.\d)?%\)", row.accessibleName())


# ------------------------------------------------------------------------------------------------ urgent tasks


def test_urgent_list_shows_the_most_urgent_open_tasks_with_all_details(page, demo_ctx):
    rows = {r.id: r for r in demo_ctx.tasks()}
    assert 0 < len(page.urgent_items) <= demo_ctx.repo.urgent_limit() == 8
    for item in page.urgent_items:
        row = rows[item.task_id]
        assert row.is_open  # finished and cancelled tasks are never urgent
        title, details = item.findChildren(ElidedLabel)
        assert title.text() == row.title
        assert (f"אחראי: {row.responsible_name}" if row.responsible_name else "ללא אחראי") in details.text()
        assert (f"עדיפות: {row.priority_name}" if row.priority_name else "ללא עדיפות") in details.text()
        due = f"יעד: {logic.fmt_date(row.current_due)}" if row.current_due else None
        assert (due in details.text()) if due else ("יעד" not in details.text())
        chip = item.findChildren(QLabel, "chipText")[0]
        assert chip.text() == row.deadline_label  # 'באיחור של 3 ימים', 'עוד יומיים', 'היום', 'ללא מועד יעד'
        assert chip.property("state") == row.deadline
        assert item.accessibleName() == f"{row.title}, {row.deadline_label}"


def test_urgent_items_do_not_clip_their_text(page):
    for item in page.urgent_items:
        for label in item.findChildren(QLabel):
            assert label.height() >= label.fontMetrics().height(), label.text()
        chip = item.findChild(QWidget, "chip")
        assert chip.height() >= chip.findChildren(QLabel)[0].fontMetrics().height()
        assert item.height() == dashboard._ITEM_HEIGHT


def test_the_deadline_chip_has_a_dot_and_a_text_for_every_state(page, demo_ctx, qtbot):
    demo_ctx.repo.set_urgent_limit(100)  # the whole list, so that every state is there
    settle(qtbot, page)
    states = {item.findChildren(QLabel, "chipText")[0].property("state") for item in page.urgent_items}
    assert {"overdue", "soon", "ok"} <= states
    for item in page.urgent_items:
        chip = item.findChild(QWidget, "chip")
        assert chip.property("state") == item.findChildren(QLabel, "chipText")[0].property("state")
        assert len(chip.findChildren(dashboard.Dot)) == 1 and chip.findChildren(QLabel)[0].text()


@pytest.mark.parametrize(
    ("rules", "key"),
    [
        (["days_left"], lambda r: (r.days_left is None, r.days_left or 0)),
        (["created"], lambda r: r.created_at),
        (["priority"], lambda r: r.priority_rank),
        (["status"], lambda r: r.status_rank),
        (["overdue_days", "priority"], lambda r: min(r.days_left or 0, 0)),
    ],
)
def test_urgent_order_follows_the_urgency_rules_of_the_settings(page, demo_ctx, qtbot, rules, key):
    rows = {r.id: r for r in demo_ctx.tasks()}
    demo_ctx.repo.set_urgent_limit(100)
    demo_ctx.repo.set_urgency_rules(rules)
    settle(qtbot, page)
    shown = [rows[i] for i in urgent_ids(page)]
    assert len(shown) == len([r for r in rows.values() if r.is_open and not r.archived]) > 20
    keys = [key(r) for r in shown]
    assert keys == sorted(keys)  # in the order the first rule asks for (ties are decided by the next rules)
    assert_consistent(page, demo_ctx)


def test_changing_the_urgency_rules_reorders_the_list(page, demo_ctx, qtbot):
    default = urgent_ids(page)
    demo_ctx.repo.set_urgency_rules(["created"])
    settle(qtbot, page)
    by_age = urgent_ids(page)
    demo_ctx.repo.set_urgency_rules(["days_left", "priority"])
    settle(qtbot, page)
    by_days = urgent_ids(page)
    assert len({tuple(default), tuple(by_age), tuple(by_days)}) == 3
    demo_ctx.repo.set_urgency_rules(logic.DEFAULT_URGENCY)
    settle(qtbot, page)
    assert urgent_ids(page) == default


def test_the_urgent_limit_decides_how_many_items_are_built(page, demo_ctx, qtbot):
    demo_ctx.repo.set_urgent_limit(3)
    settle(qtbot, page)
    assert len(page.urgent_items) == 3 and len(page.findChildren(dashboard._UrgentItem)) == 3
    demo_ctx.repo.set_urgent_limit(1)
    settle(qtbot, page)
    assert len(page.urgent_items) == 1 and len(page.findChildren(dashboard._UrgentItem)) == 1
    assert page.urgent_scroll.height() == dashboard._ITEM_HEIGHT + dashboard._ITEM_SPACING


def test_urgent_list_follows_the_filters(page, demo_ctx, qtbot):
    dep = departments_with_tasks(demo_ctx)[0]
    demo_ctx.filters.set(department_id=dep)
    settle(qtbot, page)
    rows = {r.id: r for r in demo_ctx.tasks()}
    assert page.urgent_items and all(rows[i].department_id == dep for i in urgent_ids(page))
    done = next(s["id"] for s in demo_ctx.repo.list_items("status") if s["kind"] == "done")
    demo_ctx.filters.set(status_id=done)
    settle(qtbot, page)
    assert (
        page.urgent_items == [] and not page.urgent_empty.isHidden()
    )  # only finished tasks: nothing is urgent


def test_clicking_an_urgent_item_opens_that_task(page, opened, qtbot):
    third = page.urgent_items[2]
    qtbot.mouseClick(third, Qt.MouseButton.LeftButton)
    assert opened == [third.task_id]
    qtbot.mouseClick(page.urgent_items[0], Qt.MouseButton.RightButton)  # only the left button opens
    qtbot.mouseClick(
        page.urgent_items[0].findChildren(ElidedLabel)[0], Qt.MouseButton.LeftButton
    )  # on its title: still the item
    assert opened == [third.task_id, page.urgent_items[0].task_id]


def test_enter_and_space_open_the_focused_urgent_item_and_arrows_walk_the_list(page, opened, qtbot):
    page.activateWindow()
    items = page.urgent_items
    items[0].setFocus()
    qtbot.waitUntil(lambda: items[0].hasFocus())
    qtbot.keyClick(items[0], Qt.Key.Key_Down)
    assert items[1].hasFocus()
    qtbot.keyClick(items[1], Qt.Key.Key_Return)
    qtbot.keyClick(items[1], Qt.Key.Key_Space)
    qtbot.keyClick(items[1], Qt.Key.Key_Up)
    assert items[0].hasFocus()
    qtbot.keyClick(items[0], Qt.Key.Key_Enter)
    qtbot.keyClick(items[0], Qt.Key.Key_X)  # other keys do nothing
    assert opened == [items[1].task_id, items[1].task_id, items[0].task_id]


def test_a_long_urgent_list_scrolls_inside_its_card_and_follows_the_keyboard(page, demo_ctx, qtbot):
    demo_ctx.repo.set_urgent_limit(30)
    settle(qtbot, page)
    scroll = page.urgent_scroll
    assert len(page.urgent_items) == 30
    assert scroll.height() == dashboard._VISIBLE_ITEMS * (dashboard._ITEM_HEIGHT + dashboard._ITEM_SPACING)
    qtbot.waitUntil(lambda: scroll.verticalScrollBar().maximum() > 0)  # the new items are laid out
    page.activateWindow()
    page.urgent_items[0].setFocus()
    qtbot.waitUntil(lambda: page.urgent_items[0].hasFocus())
    for _ in range(12):
        qtbot.keyClick(QApplication.focusWidget(), Qt.Key.Key_Down)
    focused = QApplication.focusWidget()
    assert focused is page.urgent_items[12]
    assert scroll.verticalScrollBar().value() > 0  # the list followed the focus
    visible = focused.mapTo(scroll.viewport(), focused.rect().center()).y()
    assert 0 <= visible <= scroll.viewport().height()


def test_tab_follows_the_reading_order_also_after_the_grouping_changes(page, qtbot):
    """Legend rows and urgent items are new widgets after every redraw: Tab must still go grouping, legend,
    urgent tasks, then the table card."""

    def order() -> list:
        """The widgets Tab stops at, starting with the grouping selector."""
        chain, widget = [], page.group_combo
        while len(chain) < 200:
            if widget.isVisibleTo(page) and widget.isEnabled() and widget.focusPolicy() & Qt.FocusPolicy.TabFocus:
                chain.append(widget)
            widget = widget.nextInFocusChain()
            if widget is page.group_combo:
                break
        return chain

    for key in ("department", "responsible", "priority"):
        group_by(page, key)
        qtbot.waitUntil(lambda: all(row.isVisibleTo(page) for row in page.donut.rows))  # new widgets are shown
        chain = order()
        wanted = [page.group_combo, *page.donut.rows, *page.urgent_items, page.open_button, page.table]
        assert chain[: len(wanted)] == wanted


def test_the_wheel_changes_the_grouping_only_while_the_selector_has_the_focus(page, qtbot):
    page.activateWindow()
    before = page.group_combo.currentData()
    wheel = QWheelEvent(
        QPointF(5, 5), QPointF(5, 5), QPoint(0, 0), QPoint(0, -120), Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False,
    )  # fmt: skip
    QApplication.sendEvent(page.group_combo, wheel)
    assert page.group_combo.currentData() == before and not wheel.isAccepted()  # the page gets it: it scrolls
    page.group_combo.setFocus()
    qtbot.waitUntil(lambda: page.group_combo.hasFocus())
    QApplication.sendEvent(page.group_combo, wheel)
    assert page.group_combo.currentData() != before


def test_an_urgent_item_tells_a_screen_reader_who_what_and_when(page):
    item = page.urgent_items[0]
    row = next(r for r in page.ctx.filtered() if r.id == item.task_id)
    assert row.title in item.accessibleName() and row.deadline_label in item.accessibleName()
    assert row.responsible_name in item.accessibleDescription()
    assert logic.fmt_date(row.current_due) in item.accessibleDescription()
    assert page.rate_bar.accessibleName() == dashboard.RATE_LABEL


def test_enter_on_the_focused_open_all_button_works_like_a_click(page, qtbot):
    page.activateWindow()
    page.open_button.setFocus()
    qtbot.waitUntil(lambda: page.open_button.hasFocus())
    with qtbot.waitSignal(page.open_tasks_requested, timeout=1000):
        qtbot.keyClick(page.open_button, Qt.Key.Key_Return)


def test_keyboard_focus_stays_in_the_urgent_list_after_a_redraw(page, demo_ctx, qtbot):
    page.activateWindow()
    items = page.urgent_items
    items[1].setFocus()
    qtbot.waitUntil(lambda: items[1].hasFocus())
    wanted = items[1].task_id
    demo_ctx.refresh()
    settle(qtbot, page)
    assert page.urgent_items is not items
    qtbot.waitUntil(lambda: any(i.hasFocus() for i in page.urgent_items))
    assert next(i for i in page.urgent_items if i.hasFocus()).task_id == wanted


def test_urgent_empty_state_text(empty_page):
    assert URGENT_EMPTY == "אין משימות דחופות"
    assert not empty_page.urgent_empty.isHidden() and empty_page.urgent_empty.text() == URGENT_EMPTY
    assert empty_page.urgent_scroll.isHidden()


# ------------------------------------------------------------------------------------------------ table and navigation


def test_the_compact_table_shows_the_filtered_rows(page, demo_ctx, qtbot):
    table = page.table
    assert table.visible_columns() == ["id", "title", "responsible", "due", "status", "deadline"]
    demo_ctx.filters.set(department_id=departments_with_tasks(demo_ctx)[0])
    settle(qtbot, page)
    ids = sorted(r.id for r in demo_ctx.filtered())
    shown = [int(table.model().index(i, 0).data()) for i in range(table.model().rowCount())]
    assert shown == ids
    assert page.count_label.text() == count_text(len(ids))


def test_enter_and_double_click_on_a_table_row_open_the_task(page, demo_ctx, opened, qtbot):
    table = page.table
    ids = sorted(r.id for r in demo_ctx.filtered())
    table.select_id(ids[0])
    qtbot.keyClick(table, Qt.Key.Key_Return)
    assert opened == [ids[0]]
    point = table.visualRect(table.model().index(1, 0)).center()
    qtbot.mouseClick(
        table.viewport(), Qt.MouseButton.LeftButton, pos=point
    )  # Qt ignores a double click without a click
    qtbot.mouseDClick(table.viewport(), Qt.MouseButton.LeftButton, pos=point)
    assert opened == [ids[0], ids[1]]


def test_table_selection_survives_a_redraw(page, demo_ctx, qtbot):
    target = sorted(r.id for r in demo_ctx.filtered())[3]
    page.table.select_id(target)
    demo_ctx.refresh()
    settle(qtbot, page)
    assert page.table.selected_ids() == [target]


def test_the_open_all_tasks_button_asks_for_the_tasks_page(page, qtbot):
    assert page.open_button.text() == "פתח את כל המשימות"
    with qtbot.waitSignal(page.open_tasks_requested, timeout=1000):
        qtbot.mouseClick(page.open_button, Qt.MouseButton.LeftButton)


# ------------------------------------------------------------------------------------------------ refreshing


def test_saving_a_task_refreshes_every_part_of_the_page(page, demo_ctx, qtbot):
    repo = demo_ctx.repo
    before = {k: int(v) for k, v in numbers(page).items() if k != "rate"}
    rows_before = page.table.model().rowCount()
    kinds = {s["kind"]: s["id"] for s in repo.list_items("status")}
    critical = repo.list_items("priority")[0]["id"]
    task_id = repo.save_task(
        {
            "title": "משימה חדשה שבאיחור ארוך",
            "status_id": kinds["in_progress"],
            "priority_id": critical,
            "current_due": (date.today() - timedelta(days=400)).isoformat(),
        },
        [],
        [],
    )
    settle(qtbot, page)
    after = {k: int(v) for k, v in numbers(page).items() if k != "rate"}
    assert after["total"] == before["total"] + 1 and after["in_progress"] == before["in_progress"] + 1
    assert after["overdue"] == before["overdue"] + 1 and after["done"] == before["done"]
    assert page.donut.ring.total == after["total"] and page.table.model().rowCount() == rows_before + 1
    assert page.urgent_items[0].task_id == task_id  # the most overdue critical task leads the list
    assert_consistent(page, demo_ctx)

    repo.set_task_done(task_id)  # finishing it moves it to the other card and out of the urgent list
    settle(qtbot, page)
    done = {k: int(v) for k, v in numbers(page).items() if k != "rate"}
    assert done["done"] == before["done"] + 1 and done["in_progress"] == before["in_progress"]
    assert done["overdue"] == before["overdue"] and task_id not in urgent_ids(page)
    assert_consistent(page, demo_ctx)


def test_archiving_a_task_removes_it_from_the_page(page, demo_ctx, qtbot):
    target = page.urgent_items[0].task_id
    total = int(numbers(page)["total"])
    demo_ctx.repo.set_task_archived(target, True)
    settle(qtbot, page)
    assert int(numbers(page)["total"]) == total - 1 and target not in urgent_ids(page)
    assert_consistent(page, demo_ctx)


def test_a_new_day_changes_the_deadline_numbers(page, demo_ctx, qtbot):
    demo_ctx.set_today(date.today() + timedelta(days=3650))
    settle(qtbot, page)
    rows = [r for r in demo_ctx.filtered() if r.is_open and r.current_due]
    assert numbers(page)["overdue"] == str(len(rows)) and numbers(page)["soon"] == "0"
    assert_consistent(page, demo_ctx)
    demo_ctx.set_today(None)
    settle(qtbot, page)
    assert_consistent(page, demo_ctx)


def test_several_changes_in_one_turn_redraw_once(page, demo_ctx, qtbot, monkeypatch):
    dep = departments_with_tasks(demo_ctx)[0]
    calls: list[int] = []
    original = demo_ctx.filtered
    monkeypatch.setattr(demo_ctx, "filtered", lambda *a, **k: calls.append(1) or original(*a, **k))
    demo_ctx.filters.set(department_id=dep)
    demo_ctx.filters.set(year=date.today().year)
    demo_ctx.filters.set(text="ניסוי")
    demo_ctx.refresh()
    settle(qtbot, page)
    assert len(calls) == 1  # one call of ctx.filtered() per redraw, for all the parts of the page
    assert_consistent(page, demo_ctx)


def test_one_filtered_call_per_refresh(page, demo_ctx, monkeypatch):
    calls: list[int] = []
    original = demo_ctx.filtered
    monkeypatch.setattr(demo_ctx, "filtered", lambda *a, **k: calls.append(1) or original(*a, **k))
    page.refresh()
    assert len(calls) == 1


# ------------------------------------------------------------------------------------------------ empty workspace


def test_an_empty_workspace_shows_zeros_and_friendly_empty_states(empty_page, ctx):
    assert [numbers(empty_page)[k] for k in FIELDS] == ["0"] * 6
    assert numbers(empty_page)["rate"] == "—" and empty_page.rate_bar.value() == 0
    assert (
        empty_page.donut.ring.slices == []
        and empty_page.donut.ring.accessibleDescription() == "אין משימות התואמות את המסננים"
    )
    assert not empty_page.urgent_empty.isHidden()
    assert not empty_page.table.empty_label.isHidden()
    assert empty_page.count_label.text() == "0 משימות"
    assert_consistent(empty_page, ctx)


def test_the_first_task_of_an_empty_workspace_appears_everywhere(empty_page, ctx, qtbot):
    status = next(s["id"] for s in ctx.repo.list_items("status") if s["kind"] == "in_progress")
    ctx.repo.save_task(
        {"title": "משימה ראשונה", "status_id": status, "current_due": date.today().isoformat()}, [], []
    )
    settle(qtbot, empty_page)
    assert (
        numbers(empty_page)["total"] == "1"
        and numbers(empty_page)["in_progress"] == "1"
        and numbers(empty_page)["soon"] == "1"
    )
    assert numbers(empty_page)["rate"] == "0%"
    assert slices_of(empty_page) == [(logic.UNASSIGNED_LABEL, 1)]  # no department yet: one grey slice
    assert urgent_ids(empty_page) and empty_page.urgent_empty.isHidden()
    assert empty_page.count_label.text() == "משימה אחת"
    assert_consistent(empty_page, ctx)


def test_only_cancelled_tasks_leave_the_completion_rate_empty(empty_page, ctx, qtbot):
    cancelled = next(s["id"] for s in ctx.repo.list_items("status") if s["kind"] == "cancelled")
    ctx.repo.save_task({"title": "משימה שבוטלה", "status_id": cancelled}, [], [])
    settle(qtbot, empty_page)
    assert numbers(empty_page)["total"] == "1" and numbers(empty_page)["rate"] == "—"
    assert empty_page.urgent_items == []


# ------------------------------------------------------------------------------------------------ layout and language


LATIN = re.compile(r"[A-Za-z]+")


def latin_words(root: QWidget) -> list[str]:
    """Latin words in the texts, tooltips and accessible names of a widget tree (task data excluded by the caller)."""
    found: list[str] = []
    for widget in [root, *root.findChildren(QWidget)]:
        texts = [widget.toolTip(), widget.accessibleName(), widget.accessibleDescription()]
        if isinstance(widget, QLabel | QAbstractButton | QAbstractSpinBox):
            texts.append(widget.text())
        if isinstance(widget, QComboBox):
            texts += [widget.itemText(i) for i in range(widget.count())]
        for text in texts:
            found += LATIN.findall(text)
    return found


def test_no_latin_text_on_the_empty_page(empty_page):
    model = empty_page.table.model()
    headers = [model.headerData(i, Qt.Orientation.Horizontal) for i in range(model.columnCount())]
    assert latin_words(empty_page) == [] and all(not LATIN.search(h) for h in headers)


def test_no_latin_text_in_the_chart_cards_and_filters_of_the_demo(page):
    assert latin_words(page.donut) == []
    assert latin_words(page.filter_panel) == []
    assert all(latin_words(card) == [] for card in page.cards.values())
    assert latin_words(page.group_combo) == []


def test_the_page_lays_out_right_to_left_with_the_distribution_on_the_right(page):
    assert page.layoutDirection() == Qt.LayoutDirection.RightToLeft
    assert (
        page.donut.mapTo(page, page.donut.rect().center()).x()
        > page.urgent_scroll.mapTo(page, page.urgent_scroll.rect().center()).x()
    )
    cards = list(page.cards.values())
    xs = [c.mapTo(page, c.rect().center()).x() for c in cards]
    assert xs == sorted(xs, reverse=True)  # the first card is the rightmost


def test_a_short_window_scrolls_vertically_and_never_sideways(demo_ctx, qtbot):
    page = make_page(demo_ctx, qtbot, 880, 560)
    assert page.verticalScrollBar().maximum() > 0
    assert page.horizontalScrollBar().maximum() == 0
    assert (
        page.widget().minimumSizeHint().width() <= 880
    )  # nothing is cut off on the smallest supported window


# ------------------------------------------------------------------------------------------------ speed


def fill(ws, count: int) -> None:
    repo = ws.repo
    departments = [repo.add_item("department", f"מחלקה {i}") for i in range(8)]
    people = [repo.add_person(f"עובד {i}", department_id=departments[i % 8]) for i in range(40)]
    statuses = [s["id"] for s in repo.list_items("status")]
    priorities = [p["id"] for p in repo.list_items("priority")]
    today = date.today()
    with repo.transaction():
        for i in range(count):
            person = people[i % 40]
            repo.save_task(
                {
                    "title": f"משימה מספר {i}",
                    "status_id": statuses[i % len(statuses)],
                    "priority_id": priorities[i % len(priorities)] if i % 9 else None,
                    "responsible_id": person,
                    "department_id": departments[(i % 40) % 8],
                    "current_due": (today + timedelta(days=i % 120 - 60)).isoformat() if i % 7 else None,
                },
                [],
                [],
            )


def test_five_thousand_tasks_stay_responsive(ws, qtbot, capsys):
    fill(ws, 5000)
    ctx = AppContext(ws)
    page = make_page(ctx, qtbot)
    t0 = time.perf_counter()
    ctx.refresh()  # drops the cached rows: loads the 5000 tasks again
    page.refresh()
    cold = time.perf_counter() - t0
    t0 = time.perf_counter()
    page.refresh()
    warm = time.perf_counter() - t0
    t0 = time.perf_counter()
    for key in logic.GROUPINGS:
        group_by(page, key)
    grouping = (time.perf_counter() - t0) / len(logic.GROUPINGS)
    with capsys.disabled():
        print(f"\n5000 tasks: reload+redraw {cold:.3f}s, redraw {warm:.3f}s, regroup {grouping:.3f}s")
    assert numbers(page)["total"] == "5000" and page.table.model().rowCount() == 5000
    assert cold < 3.0 and warm < 1.0 and grouping < 0.5
    assert len(page.urgent_items) == ctx.repo.urgent_limit() == len(page.findChildren(dashboard._UrgentItem))
    assert len(page.findChildren(QWidget)) < 400  # no widget per task anywhere on the page
    assert_consistent(page, ctx)
    ctx.deleteLater()


# ------------------------------------------------------------------------------------------------ chart clicks


def click_slice(page: DashboardPage, index: int) -> None:
    """A real mouse click in the middle of one slice of the ring."""
    ring = page.donut.ring
    edges = slice_edges([s.count for s in ring.slices])
    angle = math.radians(([0.0, *edges][index] + edges[index]) / 2)
    centre, outer, thickness = ring.geometry_of_ring()
    radius = outer - thickness / 2
    point = QPoint(round(centre.x() + radius * math.sin(angle)), round(centre.y() - radius * math.cos(angle)))
    QTest.mouseClick(ring, Qt.MouseButton.LeftButton, pos=point)


def first_clickable(page: DashboardPage) -> int:
    """Index of the largest slice that stands for one category."""
    return next(i for i, piece in enumerate(page.donut.ring.slices) if clickable(piece))


def test_clicking_a_slice_filters_the_whole_page_by_that_category(page, demo_ctx, qtbot):
    group_by(page, "department")
    settle(qtbot, page)
    index = first_clickable(page)
    piece = page.donut.ring.slices[index]
    click_slice(page, index)
    settle(qtbot, page)
    assert demo_ctx.filters.value.department_id == piece.key
    assert demo_ctx.filters.value.copy(department_id=None) == logic.Filters()  # nothing else was touched
    assert_consistent(page, demo_ctx)
    assert slices_of(page) == [(piece.label, piece.count)]
    assert page.table.model().rowCount() == piece.count == len(demo_ctx.filtered())
    assert page.filter_panel.combos["department_id"].currentData() == piece.key  # the filter panel shows it too


def test_every_grouping_turns_a_click_into_its_own_filter(page, demo_ctx, qtbot):
    for key, (_label, id_attr, _name) in logic.GROUPINGS.items():
        demo_ctx.filters.reset()
        group_by(page, key)
        settle(qtbot, page)
        pieces = page.donut.ring.slices
        if not any(clickable(piece) for piece in pieces):
            continue  # the demo has nothing but unassigned tasks for this grouping
        index = first_clickable(page)
        click_slice(page, index)
        settle(qtbot, page)
        assert getattr(demo_ctx.filters.value, id_attr) == pieces[index].key, key
        assert_consistent(page, demo_ctx)


def test_a_legend_row_filters_like_its_slice(page, demo_ctx, qtbot):
    group_by(page, "status")
    settle(qtbot, page)
    index = first_clickable(page)
    piece = page.donut.ring.slices[index]
    QTest.mouseClick(page.donut.rows[index], Qt.MouseButton.LeftButton)
    settle(qtbot, page)
    assert demo_ctx.filters.value.status_id == piece.key
    assert page.back_button.isEnabled()


def test_unassigned_and_merged_slices_do_not_filter(page, demo_ctx, qtbot):
    group_by(page, "department")
    settle(qtbot, page)
    index = next(i for i, piece in enumerate(page.donut.ring.slices) if piece.key is None)  # "לא מוגדר"
    click_slice(page, index)
    QTest.mouseClick(page.donut.rows[index], Qt.MouseButton.LeftButton)
    settle(qtbot, page)
    assert demo_ctx.filters.value == logic.Filters()
    assert not page.back_button.isEnabled()


def test_back_starts_disabled_and_has_a_hebrew_name(page):
    assert page.back_button.text() == dashboard.BACK_TEXT == "חזרה צעד אחורה"
    assert not page.back_button.isEnabled()


def test_back_takes_the_chart_click_back_and_the_page_returns_to_how_it_was(page, demo_ctx, qtbot):
    before = [(s.key, s.count) for s in page.donut.ring.slices]
    everything = len(demo_ctx.filtered())
    click_slice(page, first_clickable(page))
    settle(qtbot, page)
    assert page.back_button.isEnabled() and len(demo_ctx.filtered()) < everything
    assert "מחלקה" in page.back_button.toolTip()
    page.back_button.click()
    settle(qtbot, page)
    assert demo_ctx.filters.value == logic.Filters()
    assert [(s.key, s.count) for s in page.donut.ring.slices] == before
    assert len(demo_ctx.filtered()) == everything
    assert not page.back_button.isEnabled()
    assert_consistent(page, demo_ctx)


def test_two_chart_clicks_are_taken_back_one_at_a_time(page, demo_ctx, qtbot):
    group_by(page, "department")
    settle(qtbot, page)
    click_slice(page, first_clickable(page))
    department = demo_ctx.filters.value.department_id
    group_by(page, "responsible")
    settle(qtbot, page)
    click_slice(page, first_clickable(page))
    settle(qtbot, page)
    person = demo_ctx.filters.value.responsible_id
    assert department is not None and person is not None
    assert_consistent(page, demo_ctx)
    page.back_button.click()  # the person goes, the department stays
    settle(qtbot, page)
    assert demo_ctx.filters.value.responsible_id is None and demo_ctx.filters.value.department_id == department
    assert page.back_button.isEnabled()
    assert "מחלקה" in page.back_button.toolTip()
    page.back_button.click()
    settle(qtbot, page)
    assert demo_ctx.filters.value == logic.Filters()
    assert not page.back_button.isEnabled()
    assert_consistent(page, demo_ctx)


def test_back_only_undoes_the_chart_click_not_other_filters(page, demo_ctx, qtbot):
    click_slice(page, first_clickable(page))
    demo_ctx.filters.set(year=date.today().year, text="א")  # changed by hand afterwards
    settle(qtbot, page)
    page.back_button.click()
    settle(qtbot, page)
    f = demo_ctx.filters.value
    assert f.department_id is None and f.year == date.today().year and f.text == "א"


def test_a_filter_changed_or_reset_elsewhere_can_no_longer_be_taken_back(page, demo_ctx, qtbot):
    click_slice(page, first_clickable(page))
    assert page.back_button.isEnabled()
    demo_ctx.filters.reset()  # the reset button of the filter panel
    assert not page.back_button.isEnabled()
    click_slice(page, first_clickable(page))
    chosen = demo_ctx.filters.value.department_id
    other = sorted({r.department_id for r in demo_ctx.tasks() if r.department_id not in (None, chosen)})
    assert other
    demo_ctx.filters.set(department_id=other[0])  # the department combo box of the filter panel
    assert not page.back_button.isEnabled()
    page.back_button.click()  # nothing happens: no step is left
    assert demo_ctx.filters.value.department_id == other[0]


def test_clicking_the_slice_that_is_already_the_filter_adds_no_step(page, demo_ctx, qtbot):
    click_slice(page, first_clickable(page))
    settle(qtbot, page)
    click_slice(page, 0)  # the only slice now
    settle(qtbot, page)
    assert len(page._drill_steps) == 1
    page.back_button.click()
    assert demo_ctx.filters.value == logic.Filters() and not page.back_button.isEnabled()


def test_the_page_explains_that_the_chart_can_be_clicked(page):
    texts = [label.text() for label in page.findChildren(QLabel)]
    assert dashboard.DRILL_HINT in texts


def test_a_task_change_keeps_the_steps_while_their_filters_stay(page, demo_ctx, qtbot):
    click_slice(page, first_clickable(page))
    settle(qtbot, page)
    demo_ctx.refresh()  # what every saved task does
    settle(qtbot, page)
    assert page.back_button.isEnabled() and len(page._drill_steps) == 1
