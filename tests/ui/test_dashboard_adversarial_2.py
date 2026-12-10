"""Adversarial tests, lens 2 (visual, Hebrew, accessibility, keyboard) for the dashboard page.

Written by an independent reviewer. Tests that FAIL point at real defects of researchmanager/ui/dashboard.py,
researchmanager/ui/donut.py or of the filter panel as it behaves inside the dashboard; the passing ones pin
behaviour that was checked and found good (hit targets, visible focus, contrast, re-entrancy).
"""

from __future__ import annotations

import dataclasses

import pytest
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtWidgets import QApplication, QLabel, QWidget

from researchmanager import logic
from researchmanager.ui.app import COLORS, DEADLINE_COLORS
from researchmanager.ui.dashboard import DashboardPage, _UrgentItem
from researchmanager.ui.donut import _Row


def make_page(ctx, qtbot, width: int = 1366, height: int = 768) -> DashboardPage:
    page = DashboardPage(ctx)
    qtbot.addWidget(page)
    page.resize(width, height)
    page.show()
    qtbot.waitExposed(page)
    page.activateWindow()
    return page


@pytest.fixture
def page(demo_ctx, qtbot) -> DashboardPage:
    return make_page(demo_ctx, qtbot)


def settle(qtbot, page: DashboardPage) -> None:
    qtbot.waitUntil(lambda: not page.ctx._soon.isActive() and not page._pending.isActive(), timeout=5000)


def tab_stops(page: DashboardPage) -> list[QWidget]:
    """The widgets that Tab visits, in order, starting at the first control of the filter panel."""
    start = page.filter_panel.toggle_button
    stops, widget = [], start
    while True:
        if widget.isVisibleTo(page) and widget.isEnabled() and widget.focusPolicy() & Qt.FocusPolicy.TabFocus:
            stops.append(widget)
        widget = widget.nextInFocusChain()
        if widget is start:
            return stops


def wheel_down(widget: QWidget) -> None:
    centre = QPointF(widget.rect().center())
    event = QWheelEvent(
        centre,
        QPointF(widget.mapToGlobal(widget.rect().center())),
        QPoint(0, 0),
        QPoint(0, -120),
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
        Qt.ScrollPhase.NoScrollPhase,
        False,
    )
    QApplication.sendEvent(widget, event)


# ------------------------------------------------------------------------------------------------ keyboard


@pytest.mark.parametrize("after_redraw", [False, True])
def test_tab_walks_the_page_from_the_top_to_the_bottom(page, demo_ctx, qtbot, after_redraw):
    """Reading order of the page: filters, the distribution card (right), the urgent card (left), then the
    table card. The legend rows and urgent items are created after the other widgets, so Tab visits them last."""
    if after_redraw:
        demo_ctx.refresh()
        settle(qtbot, page)
    stops = tab_stops(page)
    legend = [w for w in stops if isinstance(w, _Row)]
    urgent = [w for w in stops if isinstance(w, _UrgentItem)]
    assert legend and urgent
    position = {id(w): i for i, w in enumerate(stops)}
    assert position[id(page.group_combo)] < position[id(legend[0])]
    assert position[id(legend[-1])] < position[id(urgent[0])]
    assert position[id(urgent[-1])] < position[id(page.open_button)], (
        "the table card is visited before the middle row"
    )
    assert position[id(urgent[-1])] < position[id(page.table)], "the table is visited before the middle row"


@pytest.mark.parametrize("which", ["last_down", "first_up"])
def test_arrow_keys_stay_inside_the_urgent_list(page, qtbot, which):
    """Up/Down walk the urgent list; at its ends they must not throw the focus into another control."""
    items = page.urgent_items
    target = items[-1] if which == "last_down" else items[0]
    target.setFocus(Qt.FocusReason.TabFocusReason)
    qtbot.waitUntil(lambda: target.hasFocus())
    qtbot.keyClick(target, Qt.Key.Key_Down if which == "last_down" else Qt.Key.Key_Up)
    assert isinstance(QApplication.focusWidget(), _UrgentItem)


def test_the_mouse_wheel_over_the_grouping_combo_does_not_change_it(page, demo_ctx):
    """The wheel scrolls the page; a combo that is not focused must not eat it (and must not write the
    preferences file while the user only scrolls)."""
    assert not page.group_combo.hasFocus()
    before = page.group_combo.currentData()
    wheel_down(page.group_combo)
    assert page.group_combo.currentData() == before
    assert demo_ctx.workspace.prefs.get("group_by", before) == before


def test_the_mouse_wheel_over_a_filter_combo_does_not_change_the_filter(page, demo_ctx):
    combo = page.filter_panel.combos["department_id"]
    assert not combo.hasFocus() and demo_ctx.filters.value.department_id is None
    wheel_down(combo)
    assert demo_ctx.filters.value.department_id is None
    assert demo_ctx.filters.value.active_count() == 0


# ------------------------------------------------------------------------------------------------ numbers


def test_the_completion_rate_is_not_rounded_up_to_100_while_tasks_remain(page, demo_ctx):
    rows = demo_ctx.tasks()
    done = next(r for r in rows if r.status_kind == "done")
    open_row = next(r for r in rows if r.status_kind == "in_progress")
    synthetic = [dataclasses.replace(done, id=1000 + i) for i in range(199)]
    synthetic.append(dataclasses.replace(open_row, id=5000))
    demo_ctx.filtered = lambda include_archived=False: synthetic
    page.refresh()
    summary = logic.summarize(synthetic)
    assert summary.done == 199 and summary.total == 200 and summary.completion_rate < 100
    assert page.cards["rate"].value.text() != "100%"
    assert page.rate_bar.value() < 100


# ------------------------------------------------------------------------------------------------ accessibility


def test_an_urgent_item_tells_a_screen_reader_everything_the_spec_lists(page):
    """Spec 11: title, responsible person, priority, deadline, remaining days and state. Sighted users see all
    of it; the accessible text must carry it too."""
    rows = {r.id: r for r in page.ctx.filtered()}
    item = next(
        i
        for i in page.urgent_items
        if rows[i.task_id].responsible_name and rows[i.task_id].priority_name and rows[i.task_id].current_due
    )
    row = rows[item.task_id]
    spoken = f"{item.accessibleName()} {item.accessibleDescription()}"
    for part in (row.title, row.responsible_name, row.priority_name, logic.fmt_date(row.current_due)):
        assert part in spoken


def test_the_completion_bar_has_an_accessible_name(page):
    assert page.rate_bar.accessibleName()


# ------------------------------------------------------------------------------------------------ checked and good


def test_every_control_of_the_page_is_at_least_28_px_high(page):
    for widget in (page.group_combo, page.open_button, page.filter_panel.reset_button):
        assert widget.height() >= 28, widget
    assert all(row.height() >= 28 for row in page.donut.rows)
    assert all(item.height() >= 40 for item in page.urgent_items)


def test_keyboard_focus_is_drawn_on_urgent_items_and_legend_rows(page, qtbot):
    for widget in (page.urgent_items[1], page.donut.rows[1]):
        before = widget.grab().toImage()
        widget.setFocus(Qt.FocusReason.TabFocusReason)
        qtbot.waitUntil(lambda w=widget: w.hasFocus())
        assert widget.grab().toImage() != before


def _luminance(colour: str) -> float:
    channels = [int(colour.lstrip("#")[i : i + 2], 16) / 255 for i in (0, 2, 4)]
    linear = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def _contrast(a: str, b: str) -> float:
    high, low = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def test_text_colours_of_the_chips_and_captions_have_enough_contrast():
    for state, (_dot, text, soft) in DEADLINE_COLORS.items():
        assert _contrast(text, soft) >= 4.5, state
    assert _contrast(COLORS["muted"], COLORS["surface"]) >= 4.5
    assert _contrast(COLORS["text"], COLORS["surface_alt"]) >= 4.5


def test_the_deadline_chip_is_left_of_the_title_and_the_dot_right_of_its_text(page):
    """Right-to-left: the title starts at the right edge, the chip is on the other side, and inside the chip the
    dot comes first (right) and the Hebrew text after it (left)."""
    item = page.urgent_items[0]
    chip = item.findChild(QWidget, "chip")
    title = item.findChildren(QLabel)[0]
    assert chip.mapTo(item, chip.rect().center()).x() < title.mapTo(item, title.rect().center()).x()
    text = chip.findChild(QLabel, "chipText")
    dot = next(c for c in chip.children() if c.__class__.__name__ == "Dot")
    assert dot.mapTo(item, dot.rect().center()).x() > text.mapTo(item, text.rect().center()).x()


def test_a_redraw_while_the_task_dialog_is_open_does_not_destroy_the_clicked_item_under_us(
    page, demo_ctx, monkeypatch, qtbot
):
    """The dialog runs a nested event loop; saving in it redraws the page and deletes the item that was clicked
    while its mouse handler is still on the stack. That must not crash and the page must stay consistent."""
    task_id = page.urgent_items[0].task_id

    def fake_dialog(opened_id=None, parent=None):
        data = demo_ctx.repo.get_task(opened_id)
        data["notes"] = "הערה חדשה"
        demo_ctx.repo.save_task(
            data,
            data["participants"],
            [{"title": s["title"], "done": bool(s["done"])} for s in data["steps"]],
        )
        qtbot.wait(150)  # the nested loop of a modal dialog
        return True

    monkeypatch.setattr(demo_ctx, "edit_task", fake_dialog)
    qtbot.mouseClick(page.urgent_items[0], Qt.MouseButton.LeftButton)
    settle(qtbot, page)
    assert [i.task_id for i in page.urgent_items][:1] == [task_id]
    assert page.cards["total"].value.text() == str(len(demo_ctx.filtered()))
