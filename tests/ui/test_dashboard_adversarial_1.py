"""Adversarial review, lens 1 (behaviour and robustness) of DashboardPage and DonutChart.

A hurried, hostile user: the wheel over drop-downs, Enter on every control, task titles with line breaks, bidi
marks and markup, a task saved while the page is waiting inside its own click handler, stale rows, a database
that fails for a moment, deleted pages, 500 rows and random sequences of user and data actions. Every test is
bounded (no unbounded loop, and the `dialogs` fixture fails the test if a message box is requested).
"""

from __future__ import annotations

import random
import sqlite3
import time
from datetime import date, timedelta

import pytest
import shiboken6
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtGui import Qt as GuiQt  # GuiQt.mightBeRichText lives in QtGui
from PySide6.QtWidgets import QApplication, QLabel, QWidget

from researchmanager import logic
from researchmanager.repo import UserError
from researchmanager.ui import dashboard
from researchmanager.ui.context import AppContext
from researchmanager.ui.dashboard import CARDS, DashboardPage
from researchmanager.ui.donut import ElidedLabel, count_text

FIELDS = [key for key, *_ in CARDS]


# ------------------------------------------------------------------------------------------------ helpers


def settle(qtbot, page: DashboardPage) -> None:
    qtbot.waitUntil(lambda: not page.ctx._soon.isActive() and not page._pending.isActive(), timeout=5000)


def make_page(ctx, qtbot, width: int = 1366, height: int = 768) -> DashboardPage:
    page = DashboardPage(ctx)
    qtbot.addWidget(page)
    page.resize(width, height)
    page.show()
    qtbot.waitExposed(page)
    return page


def numbers(page: DashboardPage) -> dict[str, str]:
    return {key: card.value.text() for key, card in page.cards.items()}


def urgent_ids(page: DashboardPage) -> list[int]:
    return [item.task_id for item in page.urgent_items]


def status_of(ctx, kind: str) -> int:
    return next(s["id"] for s in ctx.repo.list_items("status") if s["kind"] == kind)


def add_task(ctx, title: str, kind: str = "in_progress", days: int | None = -3, **fields) -> int:
    data = {"title": title, "status_id": status_of(ctx, kind), **fields}
    if days is not None:
        data["current_due"] = (date.today() + timedelta(days=days)).isoformat()
    return ctx.repo.save_task(data, [], [])


def assert_consistent(page: DashboardPage, ctx: AppContext) -> None:
    """Cards, donut, urgent list, table and count all show the rows of ctx.filtered(), computed by logic.py."""
    rows = ctx.filtered()
    summary = logic.summarize(rows)
    for key in FIELDS:
        assert page.cards[key].value.text() == str(getattr(summary, key)), key
    expected = logic.distribution(rows, page.group_combo.currentData())
    assert [(s.key, s.count) for s in page.donut.ring.slices] == [(s.key, s.count) for s in expected]
    assert page.donut.ring.total == len(rows) == sum(s.count for s in page.donut.ring.slices)
    urgent = logic.urgent_tasks(rows, ctx.repo.urgency_rules(), ctx.repo.urgent_limit())
    assert urgent_ids(page) == [r.id for r in urgent]
    assert page.table.model().rowCount() == len(rows)
    assert page.count_label.text() == count_text(len(rows))
    assert len(page.donut.rows) == len(page.donut.ring.slices)


def wheel(widget: QWidget, delta: int = -120) -> None:
    centre = QPointF(widget.rect().center())
    event = QWheelEvent(
        centre,
        QPointF(widget.mapToGlobal(centre.toPoint())),
        QPoint(0, 0),
        QPoint(0, delta),
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
        Qt.ScrollPhase.NoScrollPhase,
        False,
    )
    QApplication.sendEvent(widget, event)


@pytest.fixture
def page(demo_ctx, qtbot) -> DashboardPage:
    return make_page(demo_ctx, qtbot)


@pytest.fixture
def empty_page(ctx, qtbot) -> DashboardPage:
    return make_page(ctx, qtbot)


# ------------------------------------------------------------------------------------------------ the wheel


def test_scrolling_the_page_over_the_grouping_drop_down_does_not_change_the_grouping(page, demo_ctx):
    """The wheel over a drop-down without focus scrolls the page; it must not silently regroup the chart
    (and rewrite workspace.json at every notch)."""
    assert not page.group_combo.hasFocus()
    before = page.group_combo.currentData()
    for delta in (-120, -120, 120, -120):
        wheel(page.group_combo, delta)
    assert page.group_combo.currentData() == before
    assert demo_ctx.workspace.prefs["group_by"] == before or "group_by" not in demo_ctx.workspace.prefs


# ------------------------------------------------------------------------------------------------ keyboard


def test_enter_on_the_focused_open_all_tasks_button_opens_the_tasks(page, qtbot):
    """A keyboard user who tabs to 'פתח את כל המשימות' and presses Enter gets what a click gives."""
    page.activateWindow()
    page.open_button.setFocus()
    qtbot.waitUntil(lambda: page.open_button.hasFocus())
    with qtbot.waitSignal(page.open_tasks_requested, timeout=1000):
        qtbot.keyClick(page.open_button, Qt.Key.Key_Return)


def test_space_on_the_focused_open_all_tasks_button_opens_the_tasks(page, qtbot):
    page.activateWindow()
    page.open_button.setFocus()
    qtbot.waitUntil(lambda: page.open_button.hasFocus())
    with qtbot.waitSignal(page.open_tasks_requested, timeout=1000):
        qtbot.keyClick(page.open_button, Qt.Key.Key_Space)


# ------------------------------------------------------------------------------------------------ odd text


def title_label(item) -> ElidedLabel:
    return item.findChildren(ElidedLabel)[0]


def test_a_title_with_line_breaks_stays_on_one_line_in_the_urgent_list(empty_page, ctx, qtbot):
    """Titles come from Excel imports and pasted text: a line break must not push the details line out."""
    task_id = add_task(ctx, "שורה ראשונה\nשורה שנייה\r\nשורה שלישית")
    settle(qtbot, empty_page)
    (item,) = empty_page.urgent_items
    assert item.task_id == task_id
    shown = QLabel.text(title_label(item))
    assert "\n" not in shown and "\r" not in shown and " " not in shown, repr(shown)
    label = title_label(item)
    assert label.sizeHint().height() <= item.height() // 2, "the title wants more than one line"


def test_a_title_that_starts_with_markup_is_shown_as_typed(empty_page, ctx, qtbot):
    text = "<b>חשוב</b> לבדוק את ה-<i>pH</i>"
    add_task(ctx, text)
    settle(qtbot, empty_page)
    (item,) = empty_page.urgent_items
    label = title_label(item)
    assert label.textFormat() == Qt.TextFormat.PlainText or not GuiQt.mightBeRichText(QLabel.text(label))


def test_a_department_name_that_starts_with_markup_is_shown_as_typed_in_the_legend(empty_page, ctx, qtbot):
    department = ctx.repo.add_item("department", "<b>מחקר</b>")
    add_task(ctx, "משימה", department_id=department)
    settle(qtbot, empty_page)
    (row,) = empty_page.donut.rows
    label = row.findChildren(ElidedLabel)[0]
    assert label.textFormat() == Qt.TextFormat.PlainText or not GuiQt.mightBeRichText(QLabel.text(label))


def test_a_name_with_an_unclosed_bidi_override_cannot_reverse_the_rest_of_the_line(empty_page, ctx, qtbot):
    person = ctx.repo.add_person("‮דנה אלון")
    add_task(
        ctx,
        "משימה עם אחראי מוזר",
        responsible_id=person,
        priority_id=ctx.repo.list_items("priority")[0]["id"],
    )
    settle(qtbot, empty_page)
    (item,) = empty_page.urgent_items
    details = QLabel.text(item.findChildren(ElidedLabel)[1])
    openers = sum(details.count(c) for c in "‪‫‭‮⁦⁧⁨")
    closers = sum(details.count(c) for c in "‬⁩")
    assert closers >= openers, f"the name leaks an open bidi control into the rest of the line: {details!r}"


def test_a_huge_title_and_a_huge_department_name_do_not_slow_or_widen_the_page(empty_page, ctx, qtbot):
    huge = "מילה" * 20000
    department = ctx.repo.add_item("department", huge)
    add_task(ctx, huge, department_id=department)
    t0 = time.perf_counter()
    settle(qtbot, empty_page)
    qtbot.wait(50)
    assert time.perf_counter() - t0 < 3.0
    assert empty_page.horizontalScrollBar().maximum() == 0
    (item,) = empty_page.urgent_items
    assert title_label(item).width() <= item.width()
    assert len(QLabel.text(title_label(item))) < len(huge)
    assert empty_page.donut.rows[0].findChildren(ElidedLabel)[0].width() <= empty_page.donut.rows[0].width()


# ------------------------------------------------------------------------------------------------ rates


@pytest.mark.xfail(
    reason="spec gap: rounding to the nearest percent shows 100% from 99.5% (same convention as logic.progress)",
    strict=True,
)
def test_the_completion_rate_never_reads_100_while_a_task_is_still_open(empty_page, ctx, monkeypatch, qtbot):
    """999 of 1000 tasks done is 99.9 %: '100%' (and a full bar) would say that nothing is left."""
    rows = [
        logic.TaskRow(id=i, title=f"משימה {i}", status_kind="done").derive(date.today())
        for i in range(1, 1000)
    ]
    rows.append(logic.TaskRow(id=1000, title="אחרונה", status_kind="in_progress").derive(date.today()))
    monkeypatch.setattr(ctx, "filtered", lambda *a, **k: rows)
    empty_page.refresh()
    assert numbers(empty_page)["done"] == "999"
    assert numbers(empty_page)["rate"] != "100%"
    assert empty_page.rate_bar.value() < 100


# ------------------------------------------------------------------------------------------------ clicking while data changes


def test_a_task_saved_while_the_dialog_of_an_urgent_click_is_open_does_not_break_the_page(
    page, demo_ctx, qtbot, monkeypatch
):
    """'שמירה והוספת משימה נוספת' saves while the dialog is open: the page redraws inside the click handler
    of the very item that was clicked, and that item is replaced before its handler returns."""
    seen: list[int] = []

    def dialog_that_saves(task_id=None, parent=None):
        seen.append(task_id)
        old_items = page.urgent_items
        add_task(demo_ctx, f"משימה שנשמרה מתוך הדיאלוג {len(seen)}", days=-500)
        qtbot.waitUntil(lambda: page.urgent_items is not old_items, timeout=3000)  # the redraw ran, inside
        return True

    monkeypatch.setattr(demo_ctx, "edit_task", dialog_that_saves)
    item = page.urgent_items[0]
    wanted = item.task_id
    with qtbot.capture_exceptions() as caught:
        qtbot.mouseClick(item, Qt.MouseButton.LeftButton)
        qtbot.keyClick(page.urgent_items[1], Qt.Key.Key_Return)
        settle(qtbot, page)
    assert caught == []
    assert seen[0] == wanted and len(seen) == 2
    assert_consistent(page, demo_ctx)


def test_rows_clicked_after_their_task_was_archived_still_ask_for_that_task_only_once(
    page, demo_ctx, qtbot, monkeypatch
):
    opened: list[int] = []
    monkeypatch.setattr(
        demo_ctx, "edit_task", lambda task_id=None, parent=None: opened.append(task_id) or False
    )
    item = page.urgent_items[0]
    demo_ctx.repo.set_task_archived(item.task_id, True)  # the redraw is still waiting for the next loop turn
    qtbot.mouseClick(item, Qt.MouseButton.LeftButton)
    settle(qtbot, page)
    assert opened == [item.task_id]
    assert item.task_id not in urgent_ids(page)
    assert_consistent(page, demo_ctx)


def test_an_urgent_item_is_a_button_for_the_left_mouse_button_only_and_ignores_a_release_elsewhere(
    page, demo_ctx, qtbot, monkeypatch
):
    opened: list[int] = []
    monkeypatch.setattr(
        demo_ctx, "edit_task", lambda task_id=None, parent=None: opened.append(task_id) or False
    )
    item = page.urgent_items[0]
    # pressed on the item, dragged away and released outside: no click
    qtbot.mousePress(item, Qt.MouseButton.LeftButton)
    qtbot.mouseRelease(item, Qt.MouseButton.LeftButton, pos=QPoint(-50, -50))
    qtbot.mouseClick(item, Qt.MouseButton.MiddleButton)
    assert opened == []


# ------------------------------------------------------------------------------------------------ the page's life


def test_a_deleted_page_leaves_the_context_quiet(demo_ctx, qtbot):
    page = make_page(demo_ctx, qtbot)
    page.hide()
    page.setParent(None)
    page.deleteLater()
    QApplication.sendPostedEvents(None, 0)
    QApplication.processEvents()
    with qtbot.capture_exceptions() as caught:
        demo_ctx.filters.set(text="לייזר")
        demo_ctx.refresh()
        demo_ctx.repo.set_urgent_limit(3)
        qtbot.wait(50)
    assert caught == []


def test_two_pages_on_one_context_show_the_same_numbers_and_urgent_list(demo_ctx, qtbot):
    first, second = make_page(demo_ctx, qtbot), make_page(demo_ctx, qtbot)
    demo_ctx.filters.set(text="ניסוי")
    settle(qtbot, first)
    qtbot.wait(20)
    assert numbers(first) == numbers(second)
    assert urgent_ids(first) == urgent_ids(second)
    assert_consistent(first, demo_ctx)
    assert_consistent(second, demo_ctx)


def test_a_hidden_page_that_was_redrawn_shows_complete_texts_when_it_is_shown_again(demo_ctx, qtbot):
    page = make_page(demo_ctx, qtbot)
    page.hide()
    task_id = add_task(
        demo_ctx, "כותרת קצרה", days=-900, priority_id=demo_ctx.repo.list_items("priority")[0]["id"]
    )
    settle(qtbot, page)
    page.show()
    qtbot.waitExposed(page)
    qtbot.wait(50)
    item = next(i for i in page.urgent_items if i.task_id == task_id)
    assert QLabel.text(title_label(item)) == "כותרת קצרה"
    assert title_label(item).width() > 100
    for row in page.donut.rows:
        label = row.findChildren(ElidedLabel)[0]
        fits = label.fontMetrics().horizontalAdvance(label.text()) <= label.width()
        assert QLabel.text(label) == label.text() or not fits


def test_a_failed_refresh_leaves_the_page_usable_and_the_next_refresh_recovers(
    demo_ctx, page, qtbot, monkeypatch
):
    """One failing read (the database is busy for a moment) must not wedge the coalescing of later redraws."""
    real = demo_ctx.repo.all_tasks

    def failing(*args, **kwargs):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(demo_ctx.repo, "all_tasks", failing)
    with qtbot.capture_exceptions():
        demo_ctx.refresh()
        qtbot.wait(50)
    monkeypatch.setattr(demo_ctx.repo, "all_tasks", real)
    demo_ctx.filters.set(text="ניסוי")
    settle(qtbot, page)
    qtbot.wait(20)
    assert_consistent(page, demo_ctx)


# ------------------------------------------------------------------------------------------------ the real dialog


def test_clicking_an_urgent_item_opens_the_real_dialog_and_saving_updates_the_page(
    page, demo_ctx, qtbot, modal
):
    item = page.urgent_items[0]
    wanted = item.task_id
    seen: dict = {}

    def edit(dialog) -> None:
        seen["id"], seen["title"] = dialog.task_id, dialog.title.text()
        dialog.title.setText("שם חדש מהדיאלוג")
        dialog.save_button.click()

    modal(edit)
    with qtbot.capture_exceptions() as caught:
        qtbot.mouseClick(item, Qt.MouseButton.LeftButton)
        settle(qtbot, page)
    assert caught == []
    assert seen["id"] == wanted
    assert demo_ctx.repo.get_task(wanted)["title"] == "שם חדש מהדיאלוג"
    assert_consistent(page, demo_ctx)
    assert page.table.model().rowCount() == len(demo_ctx.filtered())


def test_the_real_dialog_saved_with_save_and_add_another_redraws_the_page_behind_it(
    page, demo_ctx, qtbot, modal
):
    """The dialog stays open after 'שמירה והוספת משימה נוספת': the page redraws while its click handler is
    still waiting for the dialog to close."""
    item = page.urgent_items[0]
    before = int(numbers(page)["total"])

    def edit(dialog) -> None:
        dialog.title.setText("הראשונה")
        dialog.save_more_button.click()
        qtbot.wait(150)  # the page behind the dialog redraws now
        assert int(numbers(page)["total"]) == before + 0  # editing an existing task adds none
        dialog.title.setText("השנייה")
        dialog.save_more_button.click()
        qtbot.wait(150)
        dialog.reject()

    modal(edit)
    with qtbot.capture_exceptions() as caught:
        qtbot.mouseClick(item, Qt.MouseButton.LeftButton)
        settle(qtbot, page)
    assert caught == []
    assert_consistent(page, demo_ctx)


# ------------------------------------------------------------------------------------------------ stale ids and selections


def test_a_selected_table_row_that_is_archived_elsewhere_leaves_no_stale_selection(page, demo_ctx, qtbot):
    ids = sorted(r.id for r in demo_ctx.filtered())
    page.table.select_id(ids[2])
    page.table.select_id(ids[5])
    demo_ctx.repo.set_task_archived(ids[5], True)
    settle(qtbot, page)
    assert page.table.selected_ids() == []
    assert page.table.current_id() is None
    assert_consistent(page, demo_ctx)


def test_enter_on_a_table_with_no_current_row_after_a_redraw_opens_nothing(
    page, demo_ctx, qtbot, monkeypatch
):
    opened: list[int] = []
    monkeypatch.setattr(
        demo_ctx, "edit_task", lambda task_id=None, parent=None: opened.append(task_id) or False
    )
    ids = sorted(r.id for r in demo_ctx.filtered())
    page.table.select_id(ids[0])
    demo_ctx.filters.set(text="אאאאאאאאא")
    settle(qtbot, page)
    page.activateWindow()
    page.table.setFocus()
    qtbot.keyClick(page.table, Qt.Key.Key_Return)
    qtbot.keyClick(page.table, Qt.Key.Key_Space)
    assert opened == []


def test_the_focused_urgent_item_whose_task_is_finished_does_not_leave_a_dead_focus(page, demo_ctx, qtbot):
    page.activateWindow()
    item = page.urgent_items[0]
    item.setFocus()
    qtbot.waitUntil(lambda: item.hasFocus())
    demo_ctx.repo.set_task_done(item.task_id)
    settle(qtbot, page)
    qtbot.wait(30)
    focused = QApplication.focusWidget()
    assert focused is None or shiboken6.isValid(focused)
    assert_consistent(page, demo_ctx)


# ------------------------------------------------------------------------------------------------ leaks and load


def test_many_redraws_do_not_pile_up_widgets(page, demo_ctx, qtbot):
    count_before = len(page.findChildren(QWidget))
    for i in range(60):
        demo_ctx.filters.set(text="ניסוי" if i % 2 else "")
        page.refresh()
        page.group_combo.setCurrentIndex(i % page.group_combo.count())
    QApplication.sendPostedEvents(None, 0)
    qtbot.wait(50)
    assert len(page.findChildren(QWidget)) <= count_before + 40  # grouping changes legend rows only
    assert len(page.findChildren(dashboard._UrgentItem)) == len(page.urgent_items)


def make_big(ws, count: int) -> None:
    repo = ws.repo
    departments = [repo.add_item("department", f"מחלקה {i}") for i in range(6)]
    people = [repo.add_person(f"עובד {i}", department_id=departments[i % 6]) for i in range(25)]
    statuses = [s["id"] for s in repo.list_items("status")]
    today = date.today()
    with repo.transaction():
        for i in range(count):
            repo.save_task(
                {
                    "title": f"משימה {i}",
                    "status_id": statuses[i % len(statuses)],
                    "responsible_id": people[i % 25],
                    "department_id": departments[i % 6],
                    "current_due": (today + timedelta(days=i % 90 - 45)).isoformat() if i % 5 else None,
                },
                [],
                [],
            )


def test_five_hundred_rows_and_rapid_user_actions_stay_consistent(ws, qtbot):
    make_big(ws, 500)
    ctx = AppContext(ws)
    page = make_page(ctx, qtbot)
    rng = random.Random(20261210)
    departments = [d["id"] for d in ctx.repo.list_items("department")]
    people = [p["id"] for p in ctx.repo.list_people()]
    statuses = [s["id"] for s in ctx.repo.list_items("status")]
    keys = list(logic.GROUPINGS)
    t0 = time.perf_counter()
    for step in range(120):
        action = rng.choice(
            [
                "dept",
                "person",
                "status",
                "text",
                "reset",
                "group",
                "save",
                "archive",
                "done",
                "limit",
                "rules",
                "burst",
                "day",
            ]
        )
        if action == "dept":
            ctx.filters.set(department_id=rng.choice([None, *departments]))
        elif action == "person":
            ctx.filters.set(responsible_id=rng.choice([None, *people]))
        elif action == "status":
            ctx.filters.set(status_id=rng.choice([None, *statuses]))
        elif action == "text":
            ctx.filters.set(text=rng.choice(["", "משימה 1", "משימה 12", "עובד 3", "אאא", "  משימה  "]))
        elif action == "reset":
            ctx.filters.reset()
        elif action == "group":
            page.group_combo.setCurrentIndex(page.group_combo.findData(rng.choice(keys)))
        elif action == "save":
            add_task(ctx, f"חדשה {step}", days=rng.randint(-20, 20), department_id=rng.choice(departments))
        elif action == "archive":
            target = rng.choice(ctx.tasks())
            ctx.repo.set_task_archived(target.id, not target.archived)
        elif action == "done":
            open_rows = [r for r in ctx.tasks() if r.is_open and not r.archived]
            if open_rows:
                ctx.repo.set_task_done(rng.choice(open_rows).id)
        elif action == "limit":
            ctx.repo.set_urgent_limit(rng.randint(1, 20))
        elif action == "rules":
            rules = list(logic.URGENCY_CRITERIA)
            rng.shuffle(rules)
            ctx.repo.set_urgency_rules(rules[: rng.randint(0, len(rules))])
        elif action == "burst":
            for _ in range(5):
                ctx.filters.set(text=str(rng.randint(0, 9)))
            ctx.refresh()
        elif action == "day":
            ctx.set_today(date.today() + timedelta(days=rng.randint(-5, 5)))
        if rng.random() < 0.5:
            settle(qtbot, page)
            assert_consistent(page, ctx)
    settle(qtbot, page)
    assert_consistent(page, ctx)
    assert time.perf_counter() - t0 < 60
    ctx.deleteLater()


def test_the_page_does_not_raise_for_an_urgent_limit_written_directly_into_the_database(ws, qtbot):
    """A hand-edited database (limit 0, -3, text): the page still redraws without an exception."""
    ctx = AppContext(ws)
    add_task(ctx, "משימה א")
    add_task(ctx, "משימה ב", days=3)
    page = make_page(ctx, qtbot)
    with qtbot.capture_exceptions() as caught:
        for raw in ("-3", "0", "abc", "", "5"):
            ws.repo.set_setting("urgent_limit", raw)
            page.refresh()
            assert len(page.urgent_items) <= 2
    assert caught == []
    ctx.deleteLater()


# ------------------------------------------------------------------------------------------------ more hostile input


@pytest.mark.parametrize(
    "title",
    [
        "\x00 תו ריק בתחילת הכותרת",
        "🧪 ניסוי עם אימוג׳י 🧬",
        "\u200f\u200e\u200f",
        "כותרת\tעם\tטאבים",
        "Dr. Alon (PhD) - 12/12/2026 - C:\\temp\\file.txt",
        "דנה & יואב <script>alert(1)</script>",
        "א" * 5000,
        "‏שלום‏ ‎world‎ שלום",
    ],
)
def test_odd_titles_are_shown_without_an_exception_and_without_widening_the_page(
    empty_page, ctx, qtbot, title
):
    task_id = add_task(ctx, title)
    with qtbot.capture_exceptions() as caught:
        settle(qtbot, empty_page)
        qtbot.wait(30)
        empty_page.grab()
    assert caught == []
    assert task_id in urgent_ids(empty_page) and empty_page.horizontalScrollBar().maximum() == 0
    assert empty_page.table.model().rowCount() == 1
    assert_consistent(empty_page, ctx)


def test_the_elided_label_is_a_single_line_whatever_the_text_has(qtbot):
    label = ElidedLabel()
    qtbot.addWidget(label)
    label.resize(300, 24)
    label.setText("שורה אחת\nשורה שתיים\r\nשלוש\u2028ארבע")
    assert not any(c in QLabel.text(label) for c in "\n\r\u2028\u2029")


def test_hovering_and_focusing_the_legend_while_the_data_changes_is_silent(page, demo_ctx, qtbot):
    page.activateWindow()
    row = page.donut.rows[0]
    row.setFocus()
    qtbot.waitUntil(lambda: row.hasFocus())
    assert page.donut.hover == 0
    with qtbot.capture_exceptions() as caught:
        add_task(demo_ctx, "חדשה")
        settle(qtbot, page)
        page.group_combo.setCurrentIndex(3)
        qtbot.wait(30)
    assert caught == []
    assert page.donut.hover is None and page.donut.ring.hover is None
    assert all(not r.highlighted for r in page.donut.rows)


@pytest.mark.parametrize("size", [(300, 200), (880, 560), (1100, 680), (1920, 1080), (3840, 2160)])
def test_every_window_size_paints_without_an_exception(demo_ctx, qtbot, size):
    page = make_page(demo_ctx, qtbot, *size)
    with qtbot.capture_exceptions() as caught:
        page.grab()
        page.donut.grab()
    assert caught == []
    if size[0] >= 880:
        assert page.horizontalScrollBar().maximum() == 0


def test_the_filter_drop_downs_of_the_page_ignore_the_wheel_without_focus(page, demo_ctx):
    """The same wheel problem on the 14 filter drop-downs: the numbers of the whole page would change silently."""
    before = numbers(page)
    for field in ("department_id", "status_id", "branch_id", "year", "month"):
        combo = page.filter_panel.combos[field]
        assert not combo.hasFocus()
        for delta in (-120, -120, -120):
            wheel(combo, delta)
    assert demo_ctx.filters.value.active_count() == 0, demo_ctx.filters.value
    assert numbers(page) == before


def test_a_workspace_file_that_cannot_be_written_is_reported_once_per_change_and_the_chart_still_changes(
    page, demo_ctx, dialogs, monkeypatch
):
    def refuse():
        raise UserError("לא ניתן לשמור את העדפות סביבת העבודה")

    monkeypatch.setattr(demo_ctx.workspace, "save_prefs", refuse)
    dialogs.expect("error", None, None)
    page.group_combo.setCurrentIndex(page.group_combo.findData("status"))
    page.group_combo.setCurrentIndex(page.group_combo.findData("priority"))
    assert dialogs.texts("error") == ["לא ניתן לשמור את העדפות סביבת העבודה"] * 2
    assert page.group_combo.currentData() == "priority"
    assert_consistent(page, demo_ctx)


# ------------------------------------------------------------------------------------------------ inside the main window


def test_the_dashboard_in_the_main_window_follows_changes_made_while_another_page_is_shown(tmp_path, qtbot):
    from researchmanager.ui.main_window import MainWindow
    from tools.make_demo_workspace import build

    demo_ctx = AppContext(build(str(tmp_path)))
    window = MainWindow(demo_ctx)  # closing the window (end of the test) closes the workspace
    qtbot.addWidget(window)
    window.resize(1366, 768)
    window.show()
    qtbot.waitExposed(window)
    page = window.dashboard
    qtbot.mouseClick(page.open_button, Qt.MouseButton.LeftButton)
    assert window.stack.currentWidget() is window.tasks_page
    with qtbot.capture_exceptions() as caught:
        demo_ctx.filters.set(text="ניסוי")
        add_task(demo_ctx, "נוצרה כשלוח הבקרה היה מוסתר", days=-40)
        window.stack.setCurrentIndex(2)
        window.stack.setCurrentIndex(0)
        settle(qtbot, page)
        qtbot.wait(30)
    assert caught == []
    assert window.stack.currentWidget() is page
    assert_consistent(page, demo_ctx)
    demo_ctx.filters.reset()
    settle(qtbot, page)
    assert_consistent(page, demo_ctx)


def test_a_task_saved_while_the_dialog_of_a_table_row_is_open_does_not_break_the_table(
    page, demo_ctx, qtbot, monkeypatch
):
    """Enter and double click on a row: the table is reset (rows replaced) inside its own activated handler."""
    seen: list[int] = []

    def dialog_that_saves(task_id=None, parent=None):
        seen.append(task_id)
        add_task(demo_ctx, f"נשמרה בזמן הדיאלוג {len(seen)}", days=-1)
        for _ in range(10):
            qtbot.wait(10)
        return True

    monkeypatch.setattr(demo_ctx, "edit_task", dialog_that_saves)
    table = page.table
    ids = sorted(r.id for r in demo_ctx.filtered())
    with qtbot.capture_exceptions() as caught:
        table.select_id(ids[0])
        qtbot.keyClick(table, Qt.Key.Key_Return)
        point = table.visualRect(table.model().index(1, 0)).center()
        qtbot.mouseClick(table.viewport(), Qt.MouseButton.LeftButton, pos=point)
        qtbot.mouseDClick(table.viewport(), Qt.MouseButton.LeftButton, pos=point)
        settle(qtbot, page)
    assert caught == []
    assert seen[0] == ids[0] and len(seen) == 2
    assert_consistent(page, demo_ctx)
