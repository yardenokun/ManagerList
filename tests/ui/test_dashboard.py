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
from PySide6.QtGui import QColor, QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QAbstractButton, QAbstractSpinBox, QApplication, QComboBox, QLabel, QWidget

from manager_ist import logic
from manager_ist.repo import UserError
from manager_ist.ui import dashboard
from manager_ist.ui.app import COLORS, DEADLINE_COLORS
from manager_ist.ui.context import AppContext
from manager_ist.ui.dashboard import CARDS, URGENT_EMPTY, DashboardPage
from manager_ist.ui.donut import GREY, Dot, ElidedLabel, clickable, count_text, slice_edges, tooltip_text
from manager_ist.workspace import open_workspace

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
    expected = logic.distribution(rows, page.group_combo.currentData())
    assert [(s.key, s.count) for s in page.donut.ring.slices] == [(s.key, s.count) for s in expected]
    assert page.donut.ring.total == len(rows) == sum(s.count for s in page.donut.ring.slices)
    urgent = logic.urgent_tasks(rows, ctx.repo.urgency_rules(), ctx.repo.urgent_limit())
    assert urgent_ids(page) == [r.id for r in urgent]
    assert page.table.model().rowCount() == len(rows)
    assert page.count_label.text() == count_text(len(rows))


def subjects_with_tasks(ctx: AppContext) -> list[int]:
    counts = Counter(r.subject_id for r in ctx.filtered() if r.subject_id is not None)
    return [subject for subject, _n in counts.most_common()]


def dot_color(card) -> str:
    """The colour of the dot of a summary card (as '#rrggbb' in lower case)."""
    (dot,) = card.findChildren(Dot)
    return dot._color.name()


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
    assert int(shown["total"]) > 50  # the demo is big enough to make the checks meaningful


def test_the_page_shows_exactly_six_cards_with_their_labels_in_order(page):
    assert list(page.cards) == ["total", "done", "in_progress", "not_started", "soon", "overdue"]
    labels = [card.label for card in page.cards.values()]
    assert labels == ["סך המשימות", "הושלמו", "בתהליך", "טרם החלו", "מועד יעד קרוב", "באיחור"]
    assert [key for key, *_ in CARDS] == list(page.cards) == FIELDS
    assert page.cards["total"].accessibleName() == f"סך המשימות: {numbers(page)['total']}"
    xs = [card.mapTo(page, card.rect().center()).x() for card in page.cards.values()]
    assert len(set(xs)) == 6  # six cards side by side, none on top of another


def test_there_is_no_completion_rate_card_bar_or_text_any_more(page):
    assert "rate" not in page.cards and "rate" not in numbers(page)
    assert [name for name in vars(dashboard) if "rate" in name.lower()] == []
    assert [name for name in vars(page) if "rate" in name.lower()] == []
    assert not hasattr(logic.Summary(), "completion_rate")
    for widget in [page, *page.findChildren(QWidget)]:
        shown = [widget.toolTip(), widget.accessibleName(), getattr(widget, "text", lambda: "")()]
        assert not [t for t in shown if isinstance(t, str) and ("שיעור השלמה" in t or "ללא משימות שבוטלו" in t)]


def test_each_card_has_its_own_dot_colour(page):
    expected = {
        "total": COLORS["blue"],
        "done": DEADLINE_COLORS[logic.DEADLINE_OK][0],  # green
        "in_progress": COLORS["yellow"],
        "not_started": GREY,
        "soon": DEADLINE_COLORS[logic.DEADLINE_SOON][0],  # orange
        "overdue": DEADLINE_COLORS[logic.DEADLINE_OVERDUE][0],  # red
    }
    for key, color in expected.items():
        assert dot_color(page.cards[key]) == QColor(color).name(), key
    assert COLORS["blue"] == "#2563EB" and COLORS["yellow"] == "#EAB308"
    assert DEADLINE_COLORS[logic.DEADLINE_SOON] == ("#F97316", "#9A3412", "#FFEDD5")
    assert len({dot_color(card) for card in page.cards.values()}) == 6  # no two cards share a colour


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
    subject = subjects_with_tasks(demo_ctx)[0]
    kinds = {s["kind"]: s["id"] for s in demo_ctx.repo.list_items("status") if not s["recurring"]}
    steps = [
        {"subject_id": subject},
        {"status_id": kinds["in_progress"]},
        {"priority_id": demo_ctx.repo.list_items("priority")[0]["id"]},
        {"year": date.today().year, "month": date.today().month},
        {"text": "מדידת"},
        {"title": "מדידת"},
        {"subject_id": None, "status_id": None},
    ]
    for change in steps:
        demo_ctx.filters.set(**change)
        settle(qtbot, page)
        assert_consistent(page, demo_ctx)
    demo_ctx.filters.reset()
    settle(qtbot, page)
    assert numbers(page) == everything
    assert_consistent(page, demo_ctx)


def test_a_subject_filter_is_counted_from_the_database(page, demo_ctx, qtbot):
    subject = subjects_with_tasks(demo_ctx)[0]
    demo_ctx.filters.set(subject_id=subject)
    settle(qtbot, page)
    expected = demo_ctx.workspace.conn.execute(
        "SELECT COUNT(*) FROM task WHERE archived_at IS NULL AND subject_id = ?", (subject,)
    ).fetchone()[0]
    assert (
        numbers(page)["total"]
        == str(expected)
        == str(page.donut.ring.total)
        == str(page.table.model().rowCount())
    )
    assert page.count_label.text() == count_text(expected)
    assert 0 < expected < 76


def test_the_involved_filter_counts_the_responsible_person_and_the_participants_on_the_whole_page(
    page, demo_ctx, qtbot
):
    tasks = [r for r in demo_ctx.tasks() if not r.archived]
    person = next(  # somebody who takes part in tasks that somebody else is responsible for
        p for p in demo_ctx.repo.list_people()
        if any(p["id"] in r.participant_ids for r in tasks) and any(r.responsible_id == p["id"] for r in tasks)
    )["id"]
    responsible_only = sum(r.responsible_id == person for r in tasks)
    group_by(page, "priority")
    groups = page.group_combo.currentData()
    demo_ctx.filters.set(involved_id=person)
    settle(qtbot, page)
    expected = demo_ctx.workspace.conn.execute(
        "SELECT COUNT(*) FROM task WHERE archived_at IS NULL AND (responsible_id = ? OR "
        "id IN (SELECT task_id FROM task_person WHERE person_id = ?))", (person, person)
    ).fetchone()[0]
    assert expected > responsible_only  # the participants are in
    assert numbers(page)["total"] == str(expected) == str(page.donut.ring.total) == str(page.table.model().rowCount())
    assert_consistent(page, demo_ctx)  # the cards, the chart, the urgent list and the table all follow it
    assert page.group_combo.currentData() == groups  # the chart keeps its grouping, only its rows change
    assert page.filter_panel.combos["involved_id"].currentData() == person
    assert page.filter_panel.reset_button.text() == "איפוס מסננים (1)"
    page.filter_panel.reset_button.click()
    settle(qtbot, page)
    assert demo_ctx.filters.value == logic.Filters() and numbers(page)["total"] == str(len(tasks))
    assert_consistent(page, demo_ctx)


def test_the_name_box_of_the_filter_panel_filters_cards_donut_urgent_list_and_table(page, demo_ctx, qtbot):
    everything = numbers(page)
    box = page.filter_panel.title_edit
    box.setText("בדיקת")
    qtbot.keyClick(box, Qt.Key.Key_Return)  # Enter applies the name at once
    settle(qtbot, page)
    expected = sorted(r.id for r in demo_ctx.tasks() if not r.archived and "בדיקת" in r.title)
    assert 0 < len(expected) < 76
    assert demo_ctx.filters.value == logic.Filters(title="בדיקת")
    model = page.table.model()
    assert sorted(int(model.index(i, 0).data()) for i in range(model.rowCount())) == expected
    assert numbers(page)["total"] == str(len(expected)) == str(page.donut.ring.total)
    assert page.count_label.text() == count_text(len(expected))
    assert_consistent(page, demo_ctx)
    page.filter_panel.reset_button.click()
    settle(qtbot, page)
    assert numbers(page) == everything and box.text() == ""
    assert_consistent(page, demo_ctx)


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
    assert numbers(page) == dict.fromkeys(FIELDS, "0") and len(numbers(page)) == 6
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


def test_the_grouping_selector_lists_the_eight_groupings_and_starts_on_status(page):
    combo = page.group_combo
    labels = [combo.itemText(i) for i in range(combo.count())]
    assert labels == [label for label, _id, _name in logic.GROUPINGS.values()]
    assert labels == [
        "אחראי משימה", "נותן המשימה", "מזין המשימה", "סוג משימה", "נושא", "תת־נושא", "סטטוס", "עדיפות"
    ]  # fmt: skip
    assert [combo.itemData(i) for i in range(combo.count())] == [
        "responsible", "issuer", "enterer", "type", "subject", "subtopic", "status", "priority"
    ]  # fmt: skip
    assert not [label for label in labels if label in ("ענף", "מחלקה", "קבוצה")]
    assert combo.currentText() == "סטטוס" and combo.currentData() == "status"
    assert combo.accessibleName() == "התפלגות לפי"


def test_the_chart_starts_on_the_status_of_the_tasks(page, demo_ctx):
    assert demo_ctx.workspace.prefs["group_by"] == "status"
    rows = demo_ctx.filtered()
    assert dict(slices_of(page)) == dict(Counter(r.status_name for r in rows))
    assert page.donut.ring.total == len(rows)


def test_a_new_empty_workspace_also_starts_on_the_grouping_by_status(empty_page, ctx):
    assert ctx.workspace.prefs["group_by"] == "status"
    assert empty_page.group_combo.currentData() == "status" and empty_page.group_combo.currentText() == "סטטוס"


def test_every_grouping_counts_each_task_once(page, demo_ctx):
    total = len(demo_ctx.filtered())
    for key in logic.GROUPINGS:
        group_by(page, key)
        assert page.donut.ring.total == total == sum(s.count for s in page.donut.ring.slices), key
        assert sum(s.percent for s in page.donut.ring.slices) == pytest.approx(100.0), key
        assert len(page.donut.rows) == len(page.donut.ring.slices) <= 10
        assert_consistent(page, demo_ctx)


def test_changing_the_grouping_does_not_change_the_filters(page, demo_ctx, qtbot):
    demo_ctx.filters.set(subject_id=subjects_with_tasks(demo_ctx)[0], year=date.today().year)
    settle(qtbot, page)
    before = demo_ctx.filters.value.copy()
    cards = numbers(page)
    for key in ("responsible", "status", "priority", "subject"):
        group_by(page, key)
        assert demo_ctx.filters.value == before
        assert numbers(page) == cards  # the cards follow the filters only
        assert page.filter_panel.combos["subject_id"].currentData() == before.subject_id
    demo_ctx.filters.reset()
    settle(qtbot, page)
    assert page.group_combo.currentData() == "subject"  # and the filters do not change the grouping


def test_subject_filter_with_distribution_by_person(page, demo_ctx, qtbot):
    """The example of the spec: filter to one subject, look at the tasks per person inside it."""
    tasks = [r for r in demo_ctx.tasks() if not r.archived]
    in_subject = {p: [r for r in tasks if r.subject_id == p] for p in subjects_with_tasks(demo_ctx)}
    # a chart merges more than ten categories into "אחרים": take a subject with few enough people
    subject = next(p for p, rows in in_subject.items() if len({r.responsible_id for r in rows}) <= 10)
    demo_ctx.filters.set(subject_id=subject)
    group_by(page, "responsible")
    settle(qtbot, page)
    rows = in_subject[subject]
    expected = Counter(r.responsible_name or logic.UNASSIGNED_LABEL for r in rows)
    assert dict(slices_of(page)) == dict(expected)
    assert page.donut.ring.total == len(rows)
    people = {p["name"] for p in demo_ctx.repo.list_people(include_archived=True)}
    assert {label for label, _n in slices_of(page)} <= people | {logic.UNASSIGNED_LABEL}
    assert demo_ctx.filters.value.subject_id == subject and demo_ctx.filters.value.responsible_id is None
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


@pytest.mark.parametrize("remembered", ["something-removed", "department", "branch", "group", "", None, 7])
def test_an_unknown_remembered_grouping_falls_back_to_status(demo_ctx, remembered):
    """Also the groupings that were removed (branch, department, group) of an older workspace."""
    demo_ctx.workspace.prefs["group_by"] = remembered
    page = DashboardPage(demo_ctx)
    assert page.group_combo.currentData() == "status" and page.group_combo.currentText() == "סטטוס"
    assert page.donut.ring.total == len(demo_ctx.filtered())
    page.deleteLater()


def test_a_workspace_file_with_a_removed_grouping_opens_on_status(ws, qtbot):
    (ws.folder / "workspace.json").write_text(
        json.dumps({"group_by": "department", "task_columns": ["title"]}), encoding="utf-8"
    )
    ws.close()
    reopened = open_workspace(str(ws.folder))
    try:
        assert reopened.prefs["group_by"] == "status"
        context = AppContext(reopened)
        page = make_page(context, qtbot)
        assert page.group_combo.currentData() == "status"
        context.deleteLater()
    finally:
        reopened.close()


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
    subject = subjects_with_tasks(demo_ctx)[0]
    demo_ctx.filters.set(subject_id=subject)
    settle(qtbot, page)
    rows = {r.id: r for r in demo_ctx.tasks()}
    assert page.urgent_items and all(rows[i].subject_id == subject for i in urgent_ids(page))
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

    for key in ("subject", "responsible", "priority"):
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
    demo_ctx.filters.set(subject_id=subjects_with_tasks(demo_ctx)[0])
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
    before = {k: int(v) for k, v in numbers(page).items()}
    rows_before = page.table.model().rowCount()
    kinds = {s["kind"]: s["id"] for s in repo.list_items("status") if not s["recurring"]}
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
    after = {k: int(v) for k, v in numbers(page).items()}
    assert after["total"] == before["total"] + 1 and after["in_progress"] == before["in_progress"] + 1
    assert after["overdue"] == before["overdue"] + 1 and after["done"] == before["done"]
    assert page.donut.ring.total == after["total"] and page.table.model().rowCount() == rows_before + 1
    assert page.urgent_items[0].task_id == task_id  # the most overdue critical task leads the list
    assert_consistent(page, demo_ctx)

    repo.set_task_done(task_id)  # finishing it moves it to the other card and out of the urgent list
    settle(qtbot, page)
    done = {k: int(v) for k, v in numbers(page).items()}
    assert done["done"] == before["done"] + 1 and done["in_progress"] == before["in_progress"]
    assert done["overdue"] == before["overdue"] and task_id not in urgent_ids(page)
    assert_consistent(page, demo_ctx)


def test_a_hidden_dashboard_redraws_when_it_is_shown_not_at_every_change(page, demo_ctx, qtbot):
    total = int(numbers(page)["total"])
    page.hide()
    demo_ctx.repo.save_task({"title": "משימה חדשה בזמן שהלוח מוסתר"}, [], [])
    demo_ctx.filters.set(text="ניסוי")  # the shared filters reach a hidden dashboard the same way
    qtbot.wait(40)  # longer than the coalescing of the context and of the page
    assert page._stale and numbers(page)["total"] == str(total)  # nobody sees it: nothing was drawn
    page.show()
    assert not page._stale
    assert_consistent(page, demo_ctx)
    assert numbers(page)["total"] == str(len(demo_ctx.filtered()))
    page.hide()
    demo_ctx.filters.reset()
    page.refresh()  # called directly (as the tests do), it always draws, hidden or not
    assert not page._stale and numbers(page)["total"] == str(total + 1)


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
    subject = subjects_with_tasks(demo_ctx)[0]
    calls: list[int] = []
    original = demo_ctx.filtered
    monkeypatch.setattr(demo_ctx, "filtered", lambda *a, **k: calls.append(1) or original(*a, **k))
    demo_ctx.filters.set(subject_id=subject)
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
    assert numbers(empty_page) == dict.fromkeys(FIELDS, "0") and len(numbers(empty_page)) == 6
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
    status_name = next(s["name"] for s in ctx.repo.list_items("status") if s["id"] == status)
    assert slices_of(empty_page) == [(status_name, 1)]  # the chart starts on the grouping by status
    group_by(empty_page, "subject")
    assert slices_of(empty_page) == [(logic.UNASSIGNED_LABEL, 1)]  # no subject yet: one grey slice
    assert urgent_ids(empty_page) and empty_page.urgent_empty.isHidden()
    assert empty_page.count_label.text() == "משימה אחת"
    assert_consistent(empty_page, ctx)


def test_a_cancelled_task_counts_only_in_the_total_and_is_never_urgent(empty_page, ctx, qtbot):
    cancelled = next(s["id"] for s in ctx.repo.list_items("status") if s["kind"] == "cancelled")
    past = (date.today() - timedelta(days=3)).isoformat()
    ctx.repo.save_task({"title": "משימה שבוטלה", "status_id": cancelled, "current_due": past}, [], [])
    settle(qtbot, empty_page)
    assert numbers(empty_page) == dict.fromkeys(FIELDS, "0") | {"total": "1"}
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
    subjects = [repo.add_item("subject", f"נושא {i}") for i in range(8)]
    people = [repo.add_person(f"עובד {i}") for i in range(40)]
    statuses = [s["id"] for s in repo.list_items("status") if not s["recurring"]]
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
                    "subject_id": subjects[(i % 40) % 8],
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
    group_by(page, "subject")
    settle(qtbot, page)
    index = first_clickable(page)
    piece = page.donut.ring.slices[index]
    click_slice(page, index)
    settle(qtbot, page)
    assert demo_ctx.filters.value.subject_id == piece.key
    assert demo_ctx.filters.value.copy(subject_id=None) == logic.Filters()  # nothing else was touched
    assert_consistent(page, demo_ctx)
    assert slices_of(page) == [(piece.label, piece.count)]
    assert page.table.model().rowCount() == piece.count == len(demo_ctx.filtered())
    assert page.filter_panel.combos["subject_id"].currentData() == piece.key  # the filter panel shows it too


def test_clicking_a_slice_of_the_default_grouping_filters_by_status(page, demo_ctx, qtbot):
    assert page.group_combo.currentData() == "status"
    index = first_clickable(page)
    piece = page.donut.ring.slices[index]
    click_slice(page, index)
    settle(qtbot, page)
    assert demo_ctx.filters.value == logic.Filters(status_id=piece.key)
    assert page.filter_panel.combos["status_id"].currentData() == piece.key
    assert slices_of(page) == [(piece.label, piece.count)]
    assert_consistent(page, demo_ctx)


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


@pytest.mark.parametrize(("grouping", "key"), [("subject", None), ("responsible", None), ("responsible", "others")])
def test_unassigned_and_merged_slices_do_not_filter(page, demo_ctx, qtbot, grouping, key):
    group_by(page, grouping)
    settle(qtbot, page)
    # "לא מוגדר" (nobody / no subject) and the merged "אחרים"
    index = next(i for i, piece in enumerate(page.donut.ring.slices) if piece.key == key)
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
    assert "סטטוס" in page.back_button.toolTip()  # the chart starts on the grouping by status
    page.back_button.click()
    settle(qtbot, page)
    assert demo_ctx.filters.value == logic.Filters()
    assert [(s.key, s.count) for s in page.donut.ring.slices] == before
    assert len(demo_ctx.filtered()) == everything
    assert not page.back_button.isEnabled()
    assert_consistent(page, demo_ctx)


def test_two_chart_clicks_are_taken_back_one_at_a_time(page, demo_ctx, qtbot):
    group_by(page, "subject")
    settle(qtbot, page)
    click_slice(page, first_clickable(page))
    subject = demo_ctx.filters.value.subject_id
    group_by(page, "responsible")
    settle(qtbot, page)
    click_slice(page, first_clickable(page))
    settle(qtbot, page)
    person = demo_ctx.filters.value.responsible_id
    assert subject is not None and person is not None
    assert_consistent(page, demo_ctx)
    page.back_button.click()  # the person goes, the subject stays
    settle(qtbot, page)
    assert demo_ctx.filters.value.responsible_id is None and demo_ctx.filters.value.subject_id == subject
    assert page.back_button.isEnabled()
    assert "נושא" in page.back_button.toolTip()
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
    assert f.status_id is None and f.year == date.today().year and f.text == "א"


def test_a_filter_changed_or_reset_elsewhere_can_no_longer_be_taken_back(page, demo_ctx, qtbot):
    click_slice(page, first_clickable(page))
    assert page.back_button.isEnabled()
    demo_ctx.filters.reset()  # the reset button of the filter panel
    assert not page.back_button.isEnabled()
    click_slice(page, first_clickable(page))
    chosen = demo_ctx.filters.value.status_id
    other = sorted({r.status_id for r in demo_ctx.tasks() if r.status_id not in (None, chosen)})
    assert other
    demo_ctx.filters.set(status_id=other[0])  # the status combo box of the filter panel
    assert not page.back_button.isEnabled()
    page.back_button.click()  # nothing happens: no step is left
    assert demo_ctx.filters.value.status_id == other[0]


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
