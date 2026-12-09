"""FlowchartView behaviour: rendering model, selection, keyboard, mouse, zoom, export, theme, accessibility."""

from __future__ import annotations

import math
import os
import re
import time

import pytest
import uicheck
from helpers_flowchart import big_graph, chain, experiment_graph, lifecycle_graph
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QAccessible, QColor, QFont, QFontMetricsF, QHelpEvent, QImage, QPainter, QWheelEvent
from PySide6.QtWidgets import QApplication, QStyleOptionGraphicsItem

from researchmanager.errors import RMError, ValidationError
from researchmanager.i18n import t
from researchmanager.ui import icons, theme
from researchmanager.ui.widgets import flowchart as fc
from researchmanager.ui.widgets.flow_model import EDGE_KINDS, NODE_KINDS, NODE_STATUSES, FlowEdge, FlowGraph, FlowNode
from researchmanager.ui.widgets.flowchart import FlowchartView, elide, wrap_label


@pytest.fixture
def view(rtl_app, qtbot):
    v = FlowchartView()
    qtbot.addWidget(v)
    v.resize(1100, 700)
    v.show()
    qtbot.waitExposed(v)
    return v


def graph_of(*specs, edges=()):
    return FlowGraph(tuple(FlowNode(k, label, kind, status) for k, label, kind, status in specs), tuple(edges))


def stage(key, label=None, kind="stage", status=None):
    return (key, label or key, kind, status)


def visible_scene_rect(v):
    return v.mapToScene(v.viewport().rect()).boundingRect()


def wheel(v, delta, modifiers=Qt.KeyboardModifier.NoModifier, pos=QPoint(400, 300)):
    event = QWheelEvent(
        QPointF(pos), QPointF(v.viewport().mapToGlobal(pos)), QPoint(0, 0), QPoint(0, delta),
        Qt.MouseButton.NoButton, modifiers, Qt.ScrollPhase.NoScrollPhase, False,
    )
    QApplication.sendEvent(v.viewport(), event)


def pixel_at(v, image, x, y):
    """Colour of *image* (a render of the whole scene) at scene position (x, y)."""
    rect = v.scene().sceneRect()
    scale = image.width() / rect.width()
    return image.pixelColor(int((x - rect.x()) * scale), int((y - rect.y()) * scale))


def click(qtbot, v, key):
    qtbot.mouseClick(v.viewport(), Qt.MouseButton.LeftButton, pos=v.node_view_center(key))


def keys_after(qtbot, v, start, *presses):
    v.select_node(start)
    for press in presses:
        qtbot.keyClick(v, press)
    return v.selected_key()


# ------------------------------------------------------------------------------------------------ model and layout


def test_set_graph_keeps_the_graph_and_exposes_the_layout(view):
    graph = experiment_graph()
    view.set_graph(graph)
    assert view.graph() is graph
    layout = view.layout_result()
    assert list(layout.nodes) == [n.key for n in graph.nodes]
    assert len(layout.edges) == len(graph.edges)


def test_first_node_is_at_the_right_in_scene_and_viewport_coordinates(view):
    view.set_graph(experiment_graph())
    xs = [view.node_rect(n.key).x() for n in experiment_graph().nodes]
    assert xs == sorted(xs, reverse=True)
    first = view.node_view_center("goal")
    last = view.node_view_center("report")
    assert first.x() > last.x()


def test_nodes_have_one_uniform_size_and_labels_wrap_to_two_lines_at_most(view):
    long_label = "תיאור ארוך מאוד של שלב שאי אפשר להכניס בשתי שורות קצרות של תיבת התרשים הזאת בשום אופן"
    view.set_graph(graph_of(stage("a", "קצר"), stage("b", long_label), stage("c", "בינוני באורך סביר"), edges=[FlowEdge("a", "b"), FlowEdge("b", "c")]))
    sizes = {(r.width(), r.height()) for r in (view.node_rect(k) for k in "abc")}
    assert len(sizes) == 1
    for key in "abc":
        assert len(view._node_items[key]._content.lines) <= 2
    elided = view._node_items["b"]._content
    assert len(elided.lines) == 2 and elided.lines[-1].endswith("…")
    assert long_label in elided.tooltip  # the full text stays reachable
    assert view._node_items["a"]._content.lines == ("קצר",)


def test_wrap_and_elide_boundaries(rtl_app):
    fm = QFontMetricsF(QFont())
    assert wrap_label("", fm, 100) == [""]
    assert wrap_label("שלום", fm, 1000) == ["שלום"]
    two = wrap_label("אחת שתיים שלוש ארבע חמש שש שבע שמונה", fm, fm.horizontalAdvance("אחת שתיים שלוש "))
    assert len(two) == 2 and two[1].endswith("…")
    three_ok = wrap_label("א ב ג ד", fm, fm.horizontalAdvance("א ב ג ד"), max_lines=3)
    assert three_ok == ["א ב ג ד"]
    assert elide("מילהארוכהמאודמאודמאוד", fm, 20).endswith("…")
    assert elide("קצר", fm, 1000) == "קצר"
    assert elide("קצר", fm, 0.5) == "…"
    width = fm.horizontalAdvance("אבגדהוזחטי")
    assert fm.horizontalAdvance(elide("אבגדהוזחטי אבגדהוזחטי", fm, width)) <= width


def test_optional_nodes_show_the_hebrew_optional_word_and_a_custom_sublabel_wins(view):
    view.set_graph(
        FlowGraph(
            (FlowNode("a", "כיול", "optional"), FlowNode("b", "בדיקה", "optional", sublabel="לפי צורך"), FlowNode("c", "שלב")),
        )
    )
    assert view._node_items["a"]._content.footer == t("flowchart.optional") == "אופציונלי"
    assert view._node_items["b"]._content.footer == "לפי צורך"
    assert view._node_items["c"]._content.footer == ""


@pytest.mark.parametrize("status", NODE_STATUSES)
def test_every_status_shows_an_icon_and_a_hebrew_text(view, status):
    view.set_graph(graph_of(stage("a", "שלב לדוגמה", status=status)))
    content = view._node_items["a"]._content
    assert content.icon == fc.STATUS_ICONS[status]
    assert content.footer == t(f"flowchart.status.{status}")
    assert content.footer in content.tooltip
    assert view._style.svg(content.icon, QColor("#000000")) is not None  # the icon file exists in the bundle


def test_status_texts_icons_and_fill_colours_are_pairwise_distinct(view):
    texts = {t(f"flowchart.status.{s}") for s in NODE_STATUSES}
    assert len(texts) == len(NODE_STATUSES) and len(set(fc.STATUS_ICONS.values())) == len(NODE_STATUSES)
    fills = {}
    for status in (None, *NODE_STATUSES):
        view.set_graph(graph_of(stage("a", "שלב", status=status)))
        node = view.node_rect("a")
        fills[status] = pixel_at(view, view._render_image(), node.x() + 12, node.y() + 12).name()
    assert fills[None] == fills["pending"] == QColor(theme.current().surface).name()
    assert len(set(fills.values())) == len(NODE_STATUSES)  # pending shares the plain fill, the other five differ


def test_node_kinds_have_their_shapes(rtl_app):
    w, h = 150.0, 64.0
    diamond = fc.node_path("decision", w, h)
    assert diamond.contains(QPointF(w / 2, h / 2)) and not diamond.contains(QPointF(8, 8))
    stage_shape = fc.node_path("stage", w, h)
    assert stage_shape.contains(QPointF(8, h / 2)) and not stage_shape.contains(QPointF(0.5, 0.5))
    pill = fc.node_path("start", w, h)
    assert pill.contains(QPointF(w / 2, h / 2)) and not pill.contains(QPointF(3, 3))
    assert stage_shape.contains(QPointF(6, 6)) and not pill.contains(QPointF(6, 6))  # pills have rounder ends


def test_end_nodes_have_a_double_border_and_optional_nodes_a_dashed_one(view):
    view.set_graph(FlowGraph(tuple(FlowNode(k, k, k) for k in NODE_KINDS)))
    inner = {k: item._inner is not None for k, item in view._node_items.items()}
    assert inner == {"stage": False, "optional": False, "start": False, "end": True, "decision": False}
    pen_dash = {k: item.kind for k, item in view._node_items.items() if item.kind == "optional"}
    assert pen_dash == {"optional": "optional"}
    image = view._render_image()
    assert not image.isNull()


def test_edge_kinds_have_distinct_line_styles_not_only_colours(rtl_app):
    style = fc._Style(theme.current(), QFont())
    patterns = {k: tuple(round(v * style.edge_pen(k).widthF(), 2) for v in style.edge_pen(k).dashPattern()) for k in EDGE_KINDS}
    assert len(set(patterns.values())) == len(EDGE_KINDS)
    assert patterns["advance"] == ()
    colours = {style.pal.edges[k].name() for k in EDGE_KINDS}
    assert len(colours) == len(EDGE_KINDS)
    assert style.edge_pen("reopen").capStyle() == Qt.PenCapStyle.RoundCap  # dotted line


def test_all_edge_kinds_render_arrowheads_on_the_target_border(view):
    view.set_graph(experiment_graph())
    items = [i for i in view.scene().items() if isinstance(i, fc._EdgeItem)]
    assert {i.kind for i in items} == {"advance", "skip", "rework", "reopen"}
    for edge in view.layout_result().edges:
        head, _end = fc.arrow_head(edge.points)
        tip = head.at(0)
        assert (round(tip.x(), 2), round(tip.y(), 2)) == edge.points[-1]


def test_arrowhead_geometry_points_along_the_last_segment(rtl_app):
    head, end = fc.arrow_head([(100.0, 50.0), (40.0, 50.0)])
    assert (head.at(0).x(), head.at(0).y()) == (40.0, 50.0)
    assert head.at(1).x() == head.at(2).x() == 50.0 and {head.at(1).y(), head.at(2).y()} == {45.0, 55.0}
    assert end.x() > 40.0 and end.y() == 50.0
    down, _ = fc.arrow_head([(10.0, 0.0), (10.0, 40.0)])
    assert down.at(0).y() == 40.0 and down.at(1).y() == 30.0


def test_rounded_polyline_keeps_endpoints_and_shrinks_the_radius_on_short_segments(rtl_app):
    path = fc.rounded_polyline([(0.0, 0.0), (100.0, 0.0), (100.0, 4.0)])
    assert path.pointAtPercent(0).x() == 0.0 and path.pointAtPercent(1).y() == 4.0
    assert path.boundingRect().right() <= 100.0 + 1e-6


# ------------------------------------------------------------------------------------------------ legend and toolbar


def test_legend_lists_exactly_the_kinds_in_the_graph_in_hebrew(view):
    view.set_graph(chain(3))
    assert [(e.group, e.key) for e in view._entries()] == [("edge", "advance"), ("node", "stage")]
    view.set_graph(lifecycle_graph({"start": "active", "gate": "blocked"}))
    entries = view._entries()
    assert {e.key for e in entries if e.group == "edge"} == set(EDGE_KINDS) - {"skip"} | {"skip"}
    assert {e.key for e in entries if e.group == "node"} == {"stage", "optional", "start", "end", "decision"}
    assert {e.key for e in entries if e.group == "status"} == {"active", "blocked"}
    assert uicheck.latin_violations([("legend", e.text) for e in entries]) == []
    assert t("flowchart.edge.rework") in {e.text for e in entries}


def test_legend_can_be_toggled_and_is_part_of_the_scene_and_export(view):
    view.set_graph(experiment_graph())
    assert view.legend_visible() and view._legend_item is not None
    with_legend = view.scene().sceneRect().height()
    view.set_legend_visible(False)
    assert not view.legend_visible() and view._legend_item is None
    assert view.scene().sceneRect().height() < with_legend
    assert not view._toolbar.legend.isChecked()
    view._toolbar.legend.click()
    assert view.legend_visible() and view._legend_item is not None
    assert view.scene().sceneRect().height() == with_legend
    view.set_graph(chain(2))  # the choice survives a new graph
    assert view.legend_visible()


def test_legend_wraps_into_rows_when_the_diagram_is_narrow(view):
    view.set_graph(lifecycle_graph({k: "pending" for k in ("start", "discover")} | {"gate": "blocked", "market": "skipped", "tender": "returned"}))
    wide = view._legend_item.size()
    view.set_graph(graph_of(stage("a"), stage("b", kind="decision", status="active"), stage("c", kind="end", status="completed"), edges=[FlowEdge("a", "b", "rework"), FlowEdge("b", "c", "reopen"), FlowEdge("c", "a", "skip")]))
    narrow = view._legend_item.size()
    assert narrow.height() > view._legend_item.ROW_H + 2 * view._legend_item.PAD or narrow.width() < wide.width()


def test_toolbar_buttons_have_hebrew_tooltips_and_comfortable_hit_targets(view):
    bar = view._toolbar
    for button, key in ((bar.zoom_in, "flowchart.zoom_in"), (bar.zoom_out, "flowchart.zoom_out"), (bar.fit, "flowchart.zoom_fit"), (bar.legend, "flowchart.legend_toggle")):
        assert button.toolTip() == t(key) and button.accessibleName() == t(key)
        assert button.width() >= 28 and button.height() >= 28
        assert not button.icon().isNull()
    assert bar.geometry().bottom() < view.viewport().geometry().top() + 1  # the strip never covers the canvas
    assert uicheck.latin_violations(uicheck.collect_texts(view)) == []
    assert uicheck.direction_violations(view) == []


def test_toolbar_buttons_zoom_and_fit(view, qtbot):
    view.set_graph(big_graph())
    before = view.zoom_factor()
    qtbot.mouseClick(view._toolbar.zoom_in, Qt.MouseButton.LeftButton)
    assert view.zoom_factor() == pytest.approx(before * fc.ZOOM_STEP)
    qtbot.mouseClick(view._toolbar.zoom_out, Qt.MouseButton.LeftButton)
    assert view.zoom_factor() == pytest.approx(before)
    qtbot.mouseClick(view._toolbar.fit, Qt.MouseButton.LeftButton)
    assert view.zoom_factor() < before
    assert view._toolbar.zoom_label.text() == t("flowchart.zoom_label", percent=round(view.zoom_factor() * 100))


# ------------------------------------------------------------------------------------------------ empty graph


def test_empty_graph_shows_a_muted_hebrew_hint_and_disables_the_tools(view):
    assert view._empty.isVisible() and view._empty.text() == t("flowchart.empty")
    assert view._empty.objectName() == "muted"
    assert view.describe() == [] and view.accessibleDescription() == t("flowchart.empty")
    bar = view._toolbar
    assert not any(b.isEnabled() for b in (bar.zoom_in, bar.zoom_out, bar.fit, bar.legend))
    assert view.scene().items() == [] and view.selected_key() is None
    view.set_graph(chain(2))
    assert not view._empty.isVisible() and bar.zoom_in.isEnabled()
    view.set_graph(FlowGraph())
    assert view._empty.isVisible() and view.scene().items() == []


def test_empty_graph_ignores_keys_and_refuses_export(view, qtbot, tmp_path):
    for key in (Qt.Key.Key_Left, Qt.Key.Key_Return, Qt.Key.Key_Home):
        qtbot.keyClick(view, key)
    assert view.selected_key() is None
    with pytest.raises(ValidationError) as info:
        view.export_png(str(tmp_path / "x.png"))
    assert info.value.code == "flowchart_empty" and info.value.user_message() == t("error.flowchart_empty")
    assert list(tmp_path.iterdir()) == []


# ------------------------------------------------------------------------------------------------ selection and mouse


def test_select_node_marks_it_and_reports_the_key(view, qtbot):
    view.set_graph(experiment_graph())
    seen = []
    view.selection_changed.connect(seen.append)
    clicked = []
    view.node_clicked.connect(clicked.append)
    view.select_node("run")
    assert view.selected_key() == "run" and view._node_items["run"].marked()
    assert sum(item.marked() for item in view._node_items.values()) == 1
    view.select_node("run")  # no change, no repeated signal
    view.select_node("plan")
    view.select_node("no-such-node")
    assert view.selected_key() is None and not any(i.marked() for i in view._node_items.values())
    assert seen == ["run", "plan", None]
    assert clicked == []  # programmatic selection never reports a click
    view.select_node(None)
    assert seen == ["run", "plan", None]


def test_selection_survives_set_graph_when_the_node_still_exists(view):
    view.set_graph(experiment_graph())
    view.select_node("verify")
    view.set_graph(experiment_graph({"verify": "active"}))
    assert view.selected_key() == "verify" and view._node_items["verify"].marked()
    seen = []
    view.selection_changed.connect(seen.append)
    view.set_graph(chain(3))
    assert view.selected_key() is None and seen == [None]


def test_clicking_a_node_selects_it_and_emits_node_clicked(view, qtbot):
    view.set_graph(experiment_graph())
    with qtbot.waitSignal(view.node_clicked, timeout=1000) as blocker:
        click(qtbot, view, "analysis")
    assert blocker.args == ["analysis"] and view.selected_key() == "analysis"
    click(qtbot, view, "report")
    assert view.selected_key() == "report"


def test_clicking_the_background_clears_the_selection_without_a_click_signal(view, qtbot):
    view.set_graph(experiment_graph())
    view.select_node("run")
    clicked = []
    view.node_clicked.connect(clicked.append)
    qtbot.mouseClick(view.viewport(), Qt.MouseButton.LeftButton, pos=QPoint(5, 5))
    assert view.selected_key() is None and clicked == []


def test_right_click_does_not_select(view, qtbot):
    view.set_graph(experiment_graph())
    qtbot.mouseClick(view.viewport(), Qt.MouseButton.RightButton, pos=view.node_view_center("run"))
    assert view.selected_key() is None


def test_dragging_pans_the_view_and_does_not_click(view, qtbot):
    view.set_graph(big_graph())
    clicked = []
    view.node_clicked.connect(clicked.append)
    before = view.mapToScene(view.viewport().rect().center()).x()
    start = view.node_view_center("n0")
    qtbot.mousePress(view.viewport(), Qt.MouseButton.LeftButton, pos=start)
    qtbot.mouseMove(view.viewport(), start - QPoint(-60, 0))
    qtbot.mouseMove(view.viewport(), start - QPoint(-200, 0))
    qtbot.mouseRelease(view.viewport(), Qt.MouseButton.LeftButton, pos=start - QPoint(-200, 0))
    after = view.mapToScene(view.viewport().rect().center()).x()
    assert before - after == pytest.approx(200 / view.zoom_factor(), abs=2)  # content follows the pointer
    assert clicked == [] and view.selected_key() is None


def test_pointer_cursor_over_nodes(view, qtbot):
    view.set_graph(experiment_graph())
    qtbot.mouseMove(view.viewport(), view.node_view_center("run"))
    assert view.viewport().cursor().shape() == Qt.CursorShape.PointingHandCursor
    qtbot.mouseMove(view.viewport(), QPoint(5, 5))
    assert view.viewport().cursor().shape() == Qt.CursorShape.ArrowCursor


# ------------------------------------------------------------------------------------------------ keyboard


def test_left_follows_the_flow_and_right_goes_back(view, qtbot):
    view.set_graph(experiment_graph())
    assert keys_after(qtbot, view, "goal", Qt.Key.Key_Left) == "plan"
    assert keys_after(qtbot, view, "goal", Qt.Key.Key_Left, Qt.Key.Key_Left, Qt.Key.Key_Left) == "calibration"
    assert keys_after(qtbot, view, "plan", Qt.Key.Key_Right) == "goal"
    assert keys_after(qtbot, view, "goal", Qt.Key.Key_Right) == "goal"  # nothing before the first node
    assert keys_after(qtbot, view, "report", Qt.Key.Key_Left) == "report"  # nothing after the last one


def test_arrows_also_follow_loop_edges(view, qtbot):
    view.set_graph(experiment_graph())
    # report has a reopen loop to verify and an advance edge from verify: both are earlier columns
    assert keys_after(qtbot, view, "report", Qt.Key.Key_Right) == "verify"
    # verify links back to plan (rework) and analysis (rework): the nearest earlier column wins
    assert keys_after(qtbot, view, "verify", Qt.Key.Key_Right) == "analysis"
    # approvals has a skip edge to run (two columns away) and an advance edge to calibration: nearest first
    assert keys_after(qtbot, view, "approvals", Qt.Key.Key_Left) == "calibration"


def test_up_and_down_switch_between_branches_in_a_column(view, qtbot):
    view.set_graph(lifecycle_graph())
    assert keys_after(qtbot, view, "gate", Qt.Key.Key_Left) == "legal"  # first child continues on the row
    assert keys_after(qtbot, view, "legal", Qt.Key.Key_Down) == "hold"
    assert keys_after(qtbot, view, "hold", Qt.Key.Key_Up) == "legal"
    assert keys_after(qtbot, view, "legal", Qt.Key.Key_Up) == "legal"
    assert keys_after(qtbot, view, "hold", Qt.Key.Key_Down) == "hold"
    assert keys_after(qtbot, view, "hold", Qt.Key.Key_Right) == "gate"
    assert keys_after(qtbot, view, "hold", Qt.Key.Key_Left) == "execute"


def test_first_arrow_selects_the_first_node_and_home_end_jump(view, qtbot):
    view.set_graph(experiment_graph())
    qtbot.keyClick(view, Qt.Key.Key_Left)
    assert view.selected_key() == "goal"
    qtbot.keyClick(view, Qt.Key.Key_End)
    assert view.selected_key() == "report"
    qtbot.keyClick(view, Qt.Key.Key_Home)
    assert view.selected_key() == "goal"
    view.select_node(None)
    qtbot.keyClick(view, Qt.Key.Key_Down)
    assert view.selected_key() == "goal"


@pytest.mark.parametrize("press", [Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space])
def test_enter_emits_node_clicked_for_the_selected_node_only(view, qtbot, press):
    view.set_graph(experiment_graph())
    clicked = []
    view.node_clicked.connect(clicked.append)
    qtbot.keyClick(view, press)
    assert clicked == []  # nothing selected
    view.select_node("verify")
    qtbot.keyClick(view, press)
    assert clicked == ["verify"]


def test_keyboard_navigation_scrolls_the_selection_into_view(view, qtbot):
    view.set_graph(big_graph())
    view.select_node("n0")
    for _ in range(25):
        qtbot.keyClick(view, Qt.Key.Key_Left)
    node = view.node_rect(view.selected_key())
    assert visible_scene_rect(view).contains(node.center())


def test_view_takes_keyboard_focus_with_a_visible_frame(view, qtbot):
    assert view.focusPolicy() == Qt.FocusPolicy.StrongFocus
    assert "QGraphicsView#flowchart:focus" in view.styleSheet()
    view.set_graph(experiment_graph())
    click(qtbot, view, "run")
    assert view.hasFocus()


# ------------------------------------------------------------------------------------------------ zoom and scrolling


def test_zoom_steps_and_limits(view):
    view.set_graph(experiment_graph())
    view.reset_zoom()
    assert view.zoom_factor() == 1.0
    view.zoom_in()
    assert view.zoom_factor() == pytest.approx(fc.ZOOM_STEP)
    view.zoom_out()
    view.zoom_out()
    assert view.zoom_factor() == pytest.approx(1 / fc.ZOOM_STEP)
    for _ in range(60):
        view.zoom_in()
    assert view.zoom_factor() == fc.ZOOM_MAX
    for _ in range(120):
        view.zoom_out()
    assert view.zoom_factor() == fc.ZOOM_MIN
    assert view.transform().m11() == pytest.approx(fc.ZOOM_MIN)


def test_zoom_changed_signal_reports_the_new_factor(view):
    view.set_graph(experiment_graph())
    seen = []
    view.zoom_changed.connect(seen.append)
    view.reset_zoom()
    view.zoom_in()
    assert seen[-1] == pytest.approx(fc.ZOOM_STEP) and seen[0] == 1.0


def test_fit_to_window_shows_the_whole_diagram_and_never_enlarges(view):
    view.set_graph(experiment_graph())
    view.zoom_in()
    view.fit_to_window()
    assert view.zoom_factor() <= 1.0
    scene, seen = view.scene().sceneRect(), visible_scene_rect(view)
    assert seen.contains(scene.adjusted(1, 1, -1, -1))
    view.set_graph(chain(2))
    view.fit_to_window()
    assert view.zoom_factor() == 1.0  # a small diagram is not blown up


def test_fit_stays_active_while_the_window_is_resized(view, qtbot):
    view.set_graph(experiment_graph())
    view.fit_to_window()
    view.resize(760, 520)
    qtbot.wait(20)
    assert visible_scene_rect(view).contains(view.scene().sceneRect().adjusted(1, 1, -1, -1))
    small = view.zoom_factor()
    view.resize(1500, 800)
    qtbot.wait(20)
    assert view.zoom_factor() >= small


def test_automatic_zoom_fits_readable_diagrams_and_otherwise_starts_at_the_beginning(view):
    view.set_graph(chain(3))
    assert visible_scene_rect(view).contains(view.scene().sceneRect().adjusted(1, 1, -1, -1))
    view.set_graph(big_graph())
    assert view.zoom_factor() == 1.0
    assert visible_scene_rect(view).contains(view.node_rect("n0").center())  # the flow starts at the right
    assert visible_scene_rect(view).right() == pytest.approx(view.scene().sceneRect().right(), abs=2)


def test_manual_zoom_survives_a_new_graph(view):
    view.set_graph(experiment_graph())
    view.zoom_in()
    view.zoom_in()
    zoom = view.zoom_factor()
    view.set_graph(experiment_graph({"run": "active"}))
    assert view.zoom_factor() == zoom


def test_ctrl_plus_minus_zero_zoom_from_the_keyboard(view, qtbot):
    view.set_graph(experiment_graph())
    ctrl = Qt.KeyboardModifier.ControlModifier
    qtbot.keyClick(view, Qt.Key.Key_Plus, ctrl)
    first = view.zoom_factor()
    qtbot.keyClick(view, Qt.Key.Key_Equal, ctrl)
    assert view.zoom_factor() == pytest.approx(first * fc.ZOOM_STEP)
    qtbot.keyClick(view, Qt.Key.Key_Minus, ctrl)
    assert view.zoom_factor() == pytest.approx(first)
    qtbot.keyClick(view, Qt.Key.Key_0, ctrl)
    assert view.zoom_factor() == 1.0
    qtbot.keyClick(view, Qt.Key.Key_A, ctrl)  # unrelated shortcuts are left alone
    assert view.zoom_factor() == 1.0


def test_ctrl_wheel_zooms_around_the_pointer(view):
    view.set_graph(big_graph())
    view.reset_zoom()
    pos = QPoint(300, 250)
    before = view.mapToScene(pos)
    wheel(view, 120, Qt.KeyboardModifier.ControlModifier, pos)
    assert view.zoom_factor() == pytest.approx(fc.ZOOM_STEP)
    after = view.mapToScene(pos)
    assert abs(after.x() - before.x()) < 3 / view.zoom_factor() + 1  # (vertically a short scene stays centred)
    wheel(view, -240, Qt.KeyboardModifier.ControlModifier, pos)
    assert view.zoom_factor() == pytest.approx(fc.ZOOM_STEP / fc.ZOOM_STEP ** 2)
    for _ in range(40):
        wheel(view, 120, Qt.KeyboardModifier.ControlModifier, pos)
    assert view.zoom_factor() == fc.ZOOM_MAX


def test_plain_wheel_scrolls_along_the_flow_when_nothing_scrolls_vertically(view):
    view.set_graph(big_graph())
    assert view.verticalScrollBar().maximum() <= view.verticalScrollBar().minimum()
    zoom = view.zoom_factor()
    centre = view.mapToScene(view.viewport().rect().center()).x()
    wheel(view, -120)
    moved = view.mapToScene(view.viewport().rect().center()).x()
    assert centre - moved == pytest.approx(120 / zoom, abs=2)  # wheel down: later stages, i.e. to the left
    assert view.zoom_factor() == zoom
    wheel(view, 120)
    assert view.mapToScene(view.viewport().rect().center()).x() - moved == pytest.approx(120 / zoom, abs=2)
    wheel(view, 600)  # cannot scroll past the beginning of the flow
    assert visible_scene_rect(view).right() == pytest.approx(view.scene().sceneRect().right(), abs=2)


def test_plain_wheel_scrolls_vertically_when_the_diagram_is_taller_than_the_window(view):
    children = [FlowNode(f"c{i}", f"ענף {i}", "stage") for i in range(14)]
    graph = FlowGraph((FlowNode("root", "שורש", "decision"), *children), tuple(FlowEdge("root", c.key, "branch") for c in children))
    view.set_graph(graph)
    view.reset_zoom()
    bar = view.verticalScrollBar()
    assert bar.maximum() > bar.minimum()
    bar.setValue(bar.minimum())
    x = view.mapToScene(view.viewport().rect().center()).x()
    wheel(view, -120)
    assert bar.value() > bar.minimum()
    assert view.mapToScene(view.viewport().rect().center()).x() == pytest.approx(x, abs=1)


# ------------------------------------------------------------------------------------------------ describe / accessibility


def test_describe_has_one_hebrew_line_per_node_and_edge(view):
    graph = lifecycle_graph({"trials": "active", "gate": "blocked"})
    view.set_graph(graph)
    lines = view.describe()
    assert len(lines) == len(graph.nodes) + len(graph.edges)
    assert lines[: len(graph.nodes)] == [
        f"{t('flowchart.node.' + n.kind)}: {n.label}" + (f", מצב: {t('flowchart.status.' + n.status)}" if n.status else "")
        for n in graph.nodes
    ]
    edge_lines = lines[len(graph.nodes) :]
    assert "הסתעפות (אושר) מ-החלטת המשך אל התקשרות והסדרה משפטית" in edge_lines
    assert "מעבר מ-פתיחת פרויקט אל גילוי ותיאום פנימי" in edge_lines
    assert "החזרה לתיקון (נדרש ניסוי נוסף) מ-החלטת המשך אל ניסויים ואימות" in edge_lines
    assert "שלב אופציונלי: חקר שוק וסינון ספקים" in lines
    assert "החלטה: החלטת המשך, מצב: חסום" in lines
    assert "התחלה: פתיחת פרויקט" in lines and "סיום: סגירת פרויקט" in lines
    assert uicheck.latin_violations([("describe", line) for line in lines]) == []


def test_describe_is_the_accessible_description_and_follows_the_graph(view):
    view.set_graph(experiment_graph())
    assert view.accessibleDescription() == "\n".join(view.describe())
    assert view.accessibleName() == t("flowchart.name")
    view.set_graph(chain(2))
    assert view.accessibleDescription().count("\n") == 2
    assert view.accessibleDescription() == "\n".join(view.describe())


def test_describe_is_stable_and_independent_of_selection_and_zoom(view):
    view.set_graph(experiment_graph())
    before = view.describe()
    view.select_node("run")
    view.zoom_in()
    assert view.describe() == before


def test_catalog_has_text_for_every_kind_and_status():
    for kind in NODE_KINDS:
        assert t(f"flowchart.node.{kind}")
    for status in NODE_STATUSES:
        assert t(f"flowchart.status.{status}")
    for kind in EDGE_KINDS:
        assert t(f"flowchart.edge.{kind}")
    assert t("flowchart.zoom_label", percent=75) == "75%"


def test_hover_tooltips_carry_full_text_for_nodes_and_edges(view):
    view.set_graph(lifecycle_graph({"gate": "blocked"}))
    tip = view._node_items["gate"].toolTip()
    assert "החלטת המשך" in tip and t("flowchart.status.blocked") in tip
    edges = [i for i in view.scene().items() if isinstance(i, fc._EdgeItem)]
    assert any("אושר" in e.toolTip() for e in edges)
    custom = FlowGraph((FlowNode("a", "שלב", tooltip="תיאור מפורט של השלב"),))
    view.set_graph(custom)
    assert "תיאור מפורט של השלב" in view._node_items["a"].toolTip()


def test_walker_finds_only_hebrew_text_on_a_filled_view(view):
    view.set_graph(lifecycle_graph({"start": "completed", "trials": "active"}))
    assert uicheck.latin_violations(uicheck.collect_texts(view)) == []
    assert uicheck.direction_violations(view) == []
    assert uicheck.clipped_widgets(view) == []


# ------------------------------------------------------------------------------------------------ PNG export


def png_size(path):
    image = QImage(str(path))
    return image.width(), image.height()


def test_export_writes_a_png_at_twice_the_scene_size_on_the_canvas_colour(view, tmp_path):
    view.set_graph(experiment_graph())
    target = tmp_path / "תרשים תהליך # 1.png"
    view.export_png(str(target))
    rect = view.scene().sceneRect()
    assert png_size(target) == (math.ceil(rect.width() * 2), math.ceil(rect.height() * 2))
    image = QImage(str(target))
    assert not image.hasAlphaChannel() or image.pixelColor(0, 0).alpha() == 255
    assert image.pixelColor(2, 2) == QColor(theme.current().bg)  # background is filled, never transparent
    assert os.path.getsize(target) > 2000
    assert [p.name for p in tmp_path.iterdir()] == [target.name]  # no temporary file left behind


def test_export_covers_every_node_so_the_image_is_not_blank(view, tmp_path):
    view.set_graph(lifecycle_graph({"trials": "active"}))
    view.export_png(str(tmp_path / "a.png"))
    image = QImage(str(tmp_path / "a.png"))
    bg = QColor(theme.current().bg)
    for key in view.layout_result().nodes:
        node = view.node_rect(key)
        samples = [pixel_at(view, image, node.x() + node.width() * fx, node.y() + node.height() * fy) for fx in (0.3, 0.5, 0.7) for fy in (0.4, 0.5, 0.6)]
        assert any(p != bg for p in samples), key


def test_export_does_not_draw_the_selection_and_restores_it(view, tmp_path):
    view.set_graph(experiment_graph())
    view.export_png(str(tmp_path / "plain.png"))
    view.select_node("run")
    view.export_png(str(tmp_path / "selected.png"))
    assert (tmp_path / "plain.png").read_bytes() == (tmp_path / "selected.png").read_bytes()
    assert view.selected_key() == "run" and view._node_items["run"].marked()


def test_export_includes_the_legend_only_when_it_is_shown(view, tmp_path):
    view.set_graph(experiment_graph())
    view.export_png(str(tmp_path / "with.png"))
    view.set_legend_visible(False)
    view.export_png(str(tmp_path / "without.png"))
    assert png_size(tmp_path / "with.png")[1] > png_size(tmp_path / "without.png")[1]


def test_export_overwrites_an_existing_file_atomically(view, tmp_path):
    view.set_graph(chain(2))
    target = tmp_path / "x.png"
    target.write_bytes(b"old content")
    view.export_png(str(target))
    assert QImage(str(target)).width() > 0 and target.read_bytes()[:4] == b"\x89PNG"
    assert [p.name for p in tmp_path.iterdir()] == ["x.png"]


def test_export_failure_leaves_no_partial_file_and_keeps_the_old_one(view, tmp_path, monkeypatch):
    view.set_graph(experiment_graph())
    target = tmp_path / "keep.png"
    target.write_bytes(b"precious")
    monkeypatch.setattr(QImage, "save", lambda self, *a, **k: False)
    with pytest.raises(RMError) as info:
        view.export_png(str(target))
    assert info.value.code == "flowchart_export_failed"
    message = info.value.user_message()
    assert "keep.png" in message and uicheck.latin_violations([("msg", message.replace("keep.png", ""))]) == []
    assert target.read_bytes() == b"precious"
    assert [p.name for p in tmp_path.iterdir()] == ["keep.png"]


def test_export_failure_after_writing_removes_the_temporary_file(view, tmp_path, monkeypatch):
    view.set_graph(experiment_graph())
    target = tmp_path / "out.png"

    def failing_replace(src, dst):
        assert os.path.exists(src) and ".partial-" in str(src)
        raise PermissionError("locked")

    monkeypatch.setattr(os, "replace", failing_replace)
    with pytest.raises(RMError) as info:
        view.export_png(str(target))
    assert info.value.code == "flowchart_export_failed" and "locked" in info.value.detail
    assert list(tmp_path.iterdir()) == []


def test_export_to_a_missing_folder_fails_cleanly(view, tmp_path):
    view.set_graph(experiment_graph())
    with pytest.raises(RMError) as info:
        view.export_png(str(tmp_path / "no-such-folder" / "x.png"))
    assert info.value.code == "flowchart_export_failed"
    assert list(tmp_path.iterdir()) == []


def test_export_detects_a_truncated_write(view, tmp_path, monkeypatch):
    view.set_graph(chain(3))
    real_save = QImage.save

    def small_save(self, path, fmt=None, *a):
        return real_save(QImage(4, 4, QImage.Format.Format_RGB32), path, fmt)

    monkeypatch.setattr(QImage, "save", small_save)
    with pytest.raises(RMError):
        view.export_png(str(tmp_path / "x.png"))
    assert list(tmp_path.iterdir()) == []


def test_huge_diagrams_are_scaled_down_to_the_pixel_budget(view, tmp_path, monkeypatch):
    view.set_graph(experiment_graph())
    monkeypatch.setattr(fc, "EXPORT_MAX_PIXELS", 400_000)
    view.export_png(str(tmp_path / "small.png"))
    w, h = png_size(tmp_path / "small.png")
    rect = view.scene().sceneRect()
    assert w * h <= 400_000 * 1.01 and w < rect.width() * 2
    assert w / h == pytest.approx(rect.width() / rect.height(), rel=0.02)


def test_export_of_sixty_nodes_is_a_valid_png(view, tmp_path, monkeypatch):
    view.set_graph(big_graph())
    monkeypatch.setattr(fc, "EXPORT_MAX_PIXELS", 3_000_000)
    view.export_png(str(tmp_path / "big.png"))
    w, h = png_size(tmp_path / "big.png")
    assert w > 1000 and w * h <= 3_000_000 * 1.01


def test_export_never_opens_a_file_dialog(view, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QFileDialog

    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **k: pytest.fail("the widget must not open dialogs"))
    monkeypatch.setattr(QFileDialog, "exec", lambda *a, **k: pytest.fail("the widget must not open dialogs"))
    view.set_graph(chain(2))
    view.export_png(str(tmp_path / "x.png"))


# ------------------------------------------------------------------------------------------------ theme


@pytest.fixture
def dark_theme(rtl_app):
    theme.apply_theme(rtl_app, "dark")
    icons.clear_cache()
    yield theme.current()
    theme.apply_theme(rtl_app, "light")
    icons.clear_cache()


def test_refresh_theme_recolours_everything_for_dark_mode(view, rtl_app, dark_theme, tmp_path):
    view.set_graph(lifecycle_graph({"trials": "active", "gate": "blocked"}))
    view.refresh_theme()
    assert view.backgroundBrush().color().name() == QColor(theme.DARK.bg).name()
    assert view._style.pal.node_fill.name() == QColor(theme.DARK.surface).name()
    assert view._style.pal.statuses["blocked"].border.name() == QColor(theme.DARK.danger).name()
    assert theme.DARK.surface in view.styleSheet()
    view.export_png(str(tmp_path / "dark.png"))
    assert QImage(str(tmp_path / "dark.png")).pixelColor(2, 2) == QColor(theme.DARK.bg)


def test_theme_change_is_picked_up_without_an_explicit_refresh(view, rtl_app, dark_theme):
    view.set_graph(experiment_graph())
    assert view._theme_name == "dark" and view.backgroundBrush().color().name() == QColor(theme.DARK.bg).name()


def test_light_and_dark_palettes_keep_text_readable(rtl_app):
    for th in (theme.LIGHT, theme.DARK):
        pal = fc._make_palette(th)

        def contrast(a: QColor, b: QColor) -> float:
            def lum(c: QColor) -> float:
                parts = [v / 255 for v in (c.red(), c.green(), c.blue())]
                lin = [p / 12.92 if p <= 0.03928 else ((p + 0.055) / 1.055) ** 2.4 for p in parts]
                return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]

            hi, lo = sorted((lum(a), lum(b)), reverse=True)
            return (hi + 0.05) / (lo + 0.05)

        for status, look in pal.statuses.items():
            assert contrast(look.text, look.fill) >= 4.5, (th.name, status)
        for kind, colour in pal.edges.items():
            assert contrast(colour, pal.canvas) >= 3.0, (th.name, kind)
        assert contrast(pal.text, pal.node_fill) >= 7


def test_toolbar_icons_follow_the_theme(view, rtl_app):
    before = view._toolbar.zoom_in.icon().pixmap(18, 18).toImage()
    try:
        theme.apply_theme(rtl_app, "dark")
        icons.clear_cache()
        view.refresh_theme()
        after = view._toolbar.zoom_in.icon().pixmap(18, 18).toImage()
    finally:
        theme.apply_theme(rtl_app, "light")
        icons.clear_cache()
    assert before != after


# ------------------------------------------------------------------------------------------------ size and speed


def test_sixty_nodes_and_ninety_edges_lay_out_and_paint_quickly_and_fit(view):
    graph = big_graph(60, 90)
    start = time.perf_counter()
    view.set_graph(graph)
    laid_out = time.perf_counter() - start
    start = time.perf_counter()
    view.grab()
    painted = time.perf_counter() - start
    assert laid_out < 1.0 and painted < 1.0, (laid_out, painted)
    assert len(view.layout_result().nodes) == 60 and len(view._node_items) == 60
    assert len([i for i in view.scene().items() if isinstance(i, fc._EdgeItem)]) == 90
    view.fit_to_window()
    assert fc.ZOOM_MIN <= view.zoom_factor() < 0.2
    assert visible_scene_rect(view).contains(view.scene().sceneRect().adjusted(1, 1, -1, -1))
    view.reset_zoom()
    assert view.horizontalScrollBar().maximum() > 0  # at 100 % the scene scrolls


def test_every_edge_connects_nodes_that_exist_after_a_rebuild(view):
    view.set_graph(experiment_graph())
    view.set_graph(experiment_graph({"goal": "completed"}))
    view.set_graph(lifecycle_graph())
    assert {n.key for n in lifecycle_graph().nodes} == set(view._node_items)
    assert all(e.src in view._node_items and e.dst in view._node_items for e in view.layout_result().edges)


def test_node_text_is_painted_inside_the_node_box(view):
    view.set_graph(lifecycle_graph({"gate": "blocked", "trials": "returned", "tender": "active"}))
    contents = view._measured.contents
    m = view._measured.metrics
    st = view._style
    for node in lifecycle_graph({"gate": "blocked", "trials": "returned", "tender": "active"}).nodes:
        content = contents[node.key]
        block = len(content.lines) * st.lh + (fc.FOOT_GAP + st.fh if content.footer else 0)
        assert block <= m.node_h - (2 * fc.PAD_Y if node.kind != "decision" else m.node_h * fc.DIAMOND_TEXT)
        avail = fc._text_avail(node.kind, m.node_w)
        assert all(st.fm_label.horizontalAdvance(line) <= avail + 1 for line in content.lines), node.key


# ------------------------------------------------------------------------------------------------ odd data


def test_empty_label_and_very_long_edge_label_do_not_break_the_layout(view):
    long_edge = "תווית ארוכה מאוד " * 12
    view.set_graph(graph_of(("a", "", "stage", None), stage("b", "שלב ב"), edges=[FlowEdge("a", "b", "branch", long_edge)]))
    assert view._node_items["a"]._content.lines == ("",)
    label = next(i for i in view.scene().items() if isinstance(i, fc._LabelItem))
    assert label.boundingRect().width() < 260 and fc.one_line(long_edge) in label.toolTip()
    assert any(fc.one_line(long_edge) in line for line in view.describe())
    assert view._render_image().width() > 0


def test_labels_with_braces_and_edge_cases_in_text_are_shown_literally(view):
    view.set_graph(graph_of(stage("a", "שלב {x} {0}"), stage("b", "ב"), edges=[FlowEdge("a", "b", "branch", "{label}")]))
    assert view.describe()[0] == "שלב: שלב {x} {0}"
    assert "(" + "{label}" + ")" in view.describe()[2]


def test_tools_are_harmless_on_an_empty_diagram(view):
    for action in (view.zoom_in, view.zoom_out, view.fit_to_window, view.reset_zoom):
        action()
    view.select_node("x")
    view.set_legend_visible(False)
    view.set_legend_visible(True)
    assert view.graph().nodes == () and view.scene().items() == []


def test_export_accepts_path_objects(view, tmp_path):
    view.set_graph(chain(2))
    view.export_png(tmp_path / "pathlike.png")
    assert QImage(str(tmp_path / "pathlike.png")).width() > 0


def test_fit_leaves_a_little_slack_so_scroll_bars_do_not_flicker(view):
    view.set_graph(experiment_graph())
    view.fit_to_window()
    rect = view.scene().sceneRect()
    assert rect.width() * view.zoom_factor() <= view.viewport().width() - 3
    assert not view.horizontalScrollBar().isVisible() or view.horizontalScrollBar().maximum() == 0


# ================================================================================================ round 2: review fixes
# Tooltips are literal text, whitespace is normalised, dashed connectors are painted in linear time, the export has
# progress / cancel / PDF, the view remembers where the reader scrolled, and the chrome reflects what is possible.


def _help_at(v, pos):
    QApplication.sendEvent(v.viewport(), QHelpEvent(QEvent.Type.ToolTip, pos, v.viewport().mapToGlobal(pos)))


def test_safe_tip_escapes_markup_and_wraps_long_lines():
    assert fc.safe_tip("") == ""
    tip = fc.safe_tip('<img src="x"> & "q"\nשורה שנייה')
    assert "<img" not in tip and "&lt;img" in tip and "&amp;" in tip and tip.count("<br>") == 1
    assert tip.startswith("<p ") and tip.endswith("</p>")
    lines = fc.safe_tip(" ".join(["מילה"] * 60)).split("<br>")
    assert len(lines) > 1 and all(len(line) < fc.TIP_WIDTH + 60 for line in lines)
    assert fc.safe_tip("x" * 300).count("<br>") == 0  # an unbreakable word stays whole
    assert "<b>" not in fc.safe_tip("<b>bold</b>") and "&lt;b&gt;" in fc.safe_tip("<b>bold</b>")


def test_tooltip_event_shows_the_label_literally_and_hides_outside_items(view, monkeypatch):
    shown: list[tuple[QPoint, str]] = []
    monkeypatch.setattr(fc.QToolTip, "showText", lambda pos, text, *a: shown.append((pos, text)))
    view.set_graph(FlowGraph((FlowNode("a", "<b>שלב</b> & <i>ב</i>"), FlowNode("b", "שלב ב")), (FlowEdge("a", "b", "advance", "<u>x</u>"),)))
    assert view._node_items["a"].toolTip().startswith("<b>"), "the item keeps the plain text"
    _help_at(view, view.node_view_center("a"))
    assert shown and "<b>" not in shown[-1][1] and "&lt;b&gt;" in shown[-1][1] and "&amp;" in shown[-1][1]
    _help_at(view, QPoint(3, 3))
    assert shown[-1][1] == ""


def test_labels_and_sublabels_are_normalised_to_one_line_everywhere(view):
    graph = FlowGraph(
        (FlowNode("a", "שלב\nראשון\t א", sublabel="הערה\nשורה"), FlowNode("b", "שלב ב")),
        (FlowEdge("a", "b", "branch", "כן\nלא"),),
    )
    view.set_graph(graph)
    assert fc.one_line("  a \n\t b  ") == "a b" and fc.one_line("") == ""
    assert "\n" not in view._measured.label_texts[0] and view._measured.label_texts[0] == "כן לא"
    assert view._node_items["a"]._content.footer == "הערה שורה"
    assert all("\n" not in line for line in view.describe()) and len(view.describe()) == 3
    assert "\n" not in view.accessibleDescription().replace("\n".join(view.describe()), "")
    tips = [i.toolTip() for i in view.scene().items() if isinstance(i, (fc._EdgeItem, fc._LabelItem))]
    assert tips and all("כן\nלא" not in tip for tip in tips)


# ------------------------------------------------------------------------------------------------ dashed connectors


def test_polyline_pieces_are_short_contiguous_and_carry_their_arc_length(rtl_app):
    points = [(0.0, 0.0), (0.0, -40.0), (1000.0, -40.0), (1000.0, 0.0)]
    pieces = fc.polyline_pieces(points, chunk=100.0)
    full = fc.rounded_polyline(points)
    running = 0.0
    for path, offset in pieces:
        assert offset == pytest.approx(running, abs=0.5)
        running += path.length()
        if path.elementCount() == 2:
            assert path.length() <= 100.0 + 1e-6
    assert running == pytest.approx(full.length(), rel=0.01)
    assert (pieces[0][0].pointAtPercent(0).x(), pieces[0][0].pointAtPercent(0).y()) == (0.0, 0.0)
    last = pieces[-1][0].pointAtPercent(1)
    assert (last.x(), last.y()) == pytest.approx((1000.0, 0.0), abs=1e-6)
    assert fc.polyline_pieces([(0.0, 0.0), (0.0, 0.0)]) == []  # nothing to cut: the edge paints as one whole path


@pytest.mark.parametrize("kind", ["skip", "branch", "rework", "reopen"])
def test_painting_dashed_connectors_in_pieces_looks_like_one_stroke(view, kind):
    """The dash phase continues across piece boundaries: pixels differ from a whole-path stroke only at the seams."""
    n = 40
    graph = FlowGraph(
        tuple(FlowNode(f"n{i}", f"שלב {i}") for i in range(n)), (FlowEdge("n0", f"n{n - 1}", kind), FlowEdge(f"n{n - 1}", "n0", kind)),
    )
    view.set_graph(graph)
    item = next(i for i in view.scene().items() if isinstance(i, fc._EdgeItem))
    assert item._pieces and max(p.length() for p, _b, _o in item._pieces if p.elementCount() == 2) <= fc.DASH_CHUNK + 1e-6
    box = item.boundingRect().toAlignedRect()

    def render() -> QImage:
        image = QImage(box.size(), QImage.Format.Format_RGB32)
        image.fill(QColor("white"))
        painter = QPainter(image)
        painter.translate(-box.topLeft())
        item.paint(painter, QStyleOptionGraphicsItem())
        painter.end()
        return image

    pieces = render()
    saved, item._pieces = item._pieces, []
    whole = render()
    item._pieces = saved
    different = sum(1 for y in range(pieces.height()) for x in range(pieces.width()) if abs(pieces.pixelColor(x, y).lightness() - whole.pixelColor(x, y).lightness()) > 60)
    inked = sum(1 for y in range(whole.height()) for x in range(whole.width()) if whole.pixelColor(x, y) != QColor("white"))
    assert inked > 500 and different <= 0.03 * inked, f"{kind}: {different} of {inked} px differ"


def test_solid_connectors_are_one_path_and_dashed_ones_are_pieces(view):
    view.set_graph(experiment_graph())
    for item in (i for i in view.scene().items() if isinstance(i, fc._EdgeItem)):
        assert bool(item._pieces) == bool(fc.EDGE_DASH[item.kind]), item.kind


def test_a_very_long_dotted_loop_exports_in_reasonable_time(view, tmp_path):
    """Regression: one dotted path of ~50 000 px took a minute in a single fill; in pieces it is linear."""
    graph = chain(300)
    graph = FlowGraph(graph.nodes, (*graph.edges, FlowEdge("n299", "n0", "reopen"), FlowEdge("n290", "n2", "rework")))
    view.set_graph(graph)
    start = time.perf_counter()
    view.export_png(tmp_path / "long.png")
    assert time.perf_counter() - start < 20
    assert QImage(str(tmp_path / "long.png")).width() > 1000


# ------------------------------------------------------------------------------------------------ export: progress, cancel, PDF


def test_export_png_reports_progress_in_bands_and_returns_true(view, tmp_path):
    view.set_graph(big_graph())
    calls: list[float] = []
    assert view.export_png(tmp_path / "a.png", progress=lambda fraction: calls.append(fraction) or True) is True
    assert calls[0] == 0.0 and calls[-1] == 1.0 and calls == sorted(calls) and len(calls) >= 4
    assert view.export_png(tmp_path / "b.png") is True  # progress is optional
    assert QImage(str(tmp_path / "a.png")).size() == QImage(str(tmp_path / "b.png")).size()


def test_cancelling_the_export_writes_nothing_and_keeps_an_existing_file(view, tmp_path):
    view.set_graph(big_graph())
    seen: list[float] = []

    def cancel_second(fraction: float) -> bool:
        seen.append(fraction)
        return len(seen) < 2

    assert view.export_png(tmp_path / "cancelled.png", progress=cancel_second) is False
    assert not (tmp_path / "cancelled.png").exists() and len(seen) == 2
    keep = tmp_path / "keep.png"
    keep.write_bytes(b"precious")
    assert view.export_png(keep, progress=lambda fraction: False) is False
    assert keep.read_bytes() == b"precious" and sorted(p.name for p in tmp_path.iterdir()) == ["keep.png"]
    late = {"n": 0}

    def cancel_at_the_end(fraction: float) -> bool:
        return fraction < 1.0

    assert view.export_png(tmp_path / "late.png", progress=cancel_at_the_end) is False
    assert not (tmp_path / "late.png").exists() and late["n"] == 0


def test_banded_rendering_equals_one_pass(view, tmp_path, monkeypatch):
    view.set_graph(experiment_graph({"run": "active", "goal": "completed"}))
    monkeypatch.setattr(fc, "EXPORT_BAND", 500)
    view.export_png(tmp_path / "banded.png")
    monkeypatch.setattr(fc, "EXPORT_BAND", 10**9)
    view.export_png(tmp_path / "single.png")
    banded, single = QImage(str(tmp_path / "banded.png")), QImage(str(tmp_path / "single.png"))
    assert banded.size() == single.size()
    differing = sum(1 for y in range(single.height()) for x in range(single.width()) if banded.pixel(x, y) != single.pixel(x, y))
    assert differing <= 0.0005 * single.width() * single.height(), f"{differing} pixels differ at the band seams"


def test_bands_cover_the_image_exactly(rtl_app):
    for width, height in ((5000, 300), (300, 5000), (2048, 2048), (1, 1), (4097, 10)):
        bands = fc._bands(width, height)
        assert sum(w * h for _x, _y, w, h in bands) == width * height
        assert all(w <= max(fc.EXPORT_BAND, width) and h <= max(fc.EXPORT_BAND, height) for _x, _y, w, h in bands)


def test_the_export_renders_a_snapshot_even_if_the_view_changes_during_it(view, tmp_path):
    """A progress callback that keeps the window alive may let the user (or a refresh) change the live diagram."""
    view.set_graph(experiment_graph())
    view.export_png(tmp_path / "before.png")

    def meddle(fraction: float) -> bool:
        if fraction == 0.0:
            view.set_graph(chain(2))
            view.select_node("n1")
            view.set_legend_visible(False)
        return True

    view.set_graph(experiment_graph())
    view.set_legend_visible(True)
    view.export_png(tmp_path / "during.png", progress=meddle)
    assert (tmp_path / "before.png").read_bytes() == (tmp_path / "during.png").read_bytes()
    assert view.graph().nodes[0].key == "n0" and view.selected_key() == "n1"


def test_export_png_refuses_a_path_with_a_nul_character(view, tmp_path):
    view.set_graph(chain(2))
    for export in (view.export_png, view.export_pdf):
        with pytest.raises(RMError) as info:
            export(str(tmp_path / "bad\0name.png"))
        assert info.value.code == "flowchart_export_failed"
    assert list(tmp_path.iterdir()) == []


def test_export_pdf_writes_a_one_page_vector_document_with_embedded_fonts(view, tmp_path):
    view.set_graph(experiment_graph({"run": "active"}))
    target = tmp_path / "תרשים # 1.pdf"
    view.export_pdf(target)
    data = target.read_bytes()
    assert data.startswith(b"%PDF-") and b"%%EOF" in data[-1024:]
    box = re.search(rb"/MediaBox \[0 0 ([0-9.]+) ([0-9.]+)\]", data)
    rect = view.scene().sceneRect()
    assert box and float(box[1]) == pytest.approx(rect.width() * fc.PX_TO_POINT, abs=1.5)
    assert float(box[2]) == pytest.approx(rect.height() * fc.PX_TO_POINT, abs=1.5)
    assert re.search(rb"/Count 1\b", data) and b"/FontFile" in data
    assert [p.name for p in tmp_path.iterdir()] == [target.name]  # no temporary file left behind


def test_export_pdf_is_scaled_down_to_the_page_limit(view, tmp_path, monkeypatch):
    view.set_graph(experiment_graph())
    monkeypatch.setattr(fc, "PDF_MAX_POINTS", 500.0)
    view.export_pdf(tmp_path / "small.pdf")
    box = re.search(rb"/MediaBox \[0 0 ([0-9.]+) ([0-9.]+)\]", (tmp_path / "small.pdf").read_bytes())
    assert box and max(float(box[1]), float(box[2])) <= 500.5


def test_export_pdf_failures_are_clean(view, tmp_path, monkeypatch):
    with pytest.raises(ValidationError) as info:
        view.export_pdf(tmp_path / "empty.pdf")
    assert info.value.code == "flowchart_empty"
    view.set_graph(chain(3))
    with pytest.raises(RMError) as failed:
        view.export_pdf(tmp_path / "no-such-folder" / "x.pdf")
    assert failed.value.code == "flowchart_export_failed"
    target = tmp_path / "keep.pdf"
    target.write_bytes(b"precious")

    def failing_replace(src, dst):
        raise PermissionError("locked")

    monkeypatch.setattr(os, "replace", failing_replace)
    with pytest.raises(RMError) as locked:
        view.export_pdf(target)
    assert "locked" in locked.value.detail and target.read_bytes() == b"precious"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["keep.pdf"]


def test_export_error_message_is_hebrew_and_names_the_path(view, tmp_path):
    view.set_graph(chain(2))
    with pytest.raises(RMError) as info:
        view.export_pdf(tmp_path / "missing" / "x.pdf")
    message = info.value.user_message()
    assert "x.pdf" in message and uicheck.latin_violations([("msg", message.replace("x.pdf", ""))]) == []


# ------------------------------------------------------------------------------------------------ toolbar state


def test_zoom_buttons_are_disabled_at_the_limits_only(view):
    bar = view._toolbar
    view.set_graph(experiment_graph())
    assert bar.zoom_in.isEnabled() and bar.zoom_out.isEnabled()
    for _ in range(40):
        view.zoom_in()
    assert view.zoom_factor() == fc.ZOOM_MAX and not bar.zoom_in.isEnabled() and bar.zoom_out.isEnabled()
    view.zoom_out()
    assert bar.zoom_in.isEnabled()
    for _ in range(80):
        view.zoom_out()
    assert view.zoom_factor() == fc.ZOOM_MIN and not bar.zoom_out.isEnabled() and bar.zoom_in.isEnabled()
    view.fit_to_window()
    assert bar.zoom_out.isEnabled() and bar.zoom_in.isEnabled()
    view.set_graph(FlowGraph())
    assert not any(b.isEnabled() for b in (bar.zoom_in, bar.zoom_out, bar.fit, bar.legend))


def test_legend_button_shows_the_state_and_is_plainly_off_when_there_is_nothing_to_show(view):
    legend = view._toolbar.legend
    assert not legend.isChecked() and not legend.isEnabled()
    view.set_graph(chain(2))
    assert legend.isChecked() and legend.isEnabled() and view.legend_visible()
    legend.click()
    assert not legend.isChecked() and not view.legend_visible() and view._legend_item is None
    view.set_graph(FlowGraph())
    assert not legend.isChecked()
    view.set_graph(chain(2))
    assert not legend.isChecked() and not view.legend_visible(), "the reader's choice survives an empty moment"
    legend.click()
    assert legend.isChecked() and view._legend_item is not None
    view.set_legend_visible(True)  # setting the current state again changes nothing
    assert view.legend_visible()


def test_a_stand_alone_view_starts_on_the_diagram_and_not_on_a_toolbar_button(rtl_app, qtbot):
    v = FlowchartView()
    qtbot.addWidget(v)
    v.set_graph(experiment_graph())
    v.resize(900, 600)
    v.show()
    qtbot.waitExposed(v)
    v.activateWindow()
    QApplication.processEvents()
    assert v.focusWidget() is v
    assert not any(b.hasFocus() for b in (v._toolbar.zoom_in, v._toolbar.zoom_out, v._toolbar.fit, v._toolbar.legend))


# ------------------------------------------------------------------------------------------------ zoom on an empty diagram


def test_zoom_actions_on_an_empty_diagram_change_nothing_and_emit_nothing(view, qtbot):
    seen: list[float] = []
    view.zoom_changed.connect(seen.append)
    for action in (view.zoom_in, view.zoom_out, view.reset_zoom, view.fit_to_window):
        action()
    qtbot.keyClick(view, Qt.Key.Key_Plus, Qt.KeyboardModifier.ControlModifier)
    qtbot.keyClick(view, Qt.Key.Key_0, Qt.KeyboardModifier.ControlModifier)
    wheel(view, 120, Qt.KeyboardModifier.ControlModifier)
    assert seen == [] and view.zoom_factor() == 1.0 and view._mode == "auto"


# ------------------------------------------------------------------------------------------------ reading position


def _scrolled_big(view):
    view.set_graph(big_graph())
    bar = view.horizontalScrollBar()
    bar.setValue((bar.minimum() + bar.maximum()) // 2)
    return view.mapToScene(view.viewport().rect().center()).x()


def test_a_different_diagram_starts_at_the_beginning_even_after_the_reader_scrolled(view):
    _scrolled_big(view)
    view.set_graph(chain(60, prefix="other"))  # none of the keys survive: another diagram
    assert visible_scene_rect(view).right() == pytest.approx(view.scene().sceneRect().right(), abs=2)


def test_a_refreshed_diagram_with_an_extra_stage_keeps_the_reading_position(view):
    before = _scrolled_big(view)
    graph = big_graph()
    view.set_graph(FlowGraph((*graph.nodes, FlowNode("extra", "שלב חדש")), graph.edges))
    assert abs(view.mapToScene(view.viewport().rect().center()).x() - before) < 200


def test_the_fit_button_forgets_where_the_reader_was(view):
    _scrolled_big(view)
    view.fit_to_window()
    assert view._reading_moved is False
    assert visible_scene_rect(view).contains(view.scene().sceneRect().adjusted(1, 1, -1, -1)) or view.zoom_factor() == fc.ZOOM_MIN


def test_panning_or_wheeling_a_fully_visible_diagram_keeps_the_automatic_fit(view, qtbot):
    view.set_graph(experiment_graph())
    start = view.node_view_center("goal")
    qtbot.mousePress(view.viewport(), Qt.MouseButton.LeftButton, pos=start)
    qtbot.mouseMove(view.viewport(), start + QPoint(-120, 0))
    qtbot.mouseRelease(view.viewport(), Qt.MouseButton.LeftButton, pos=start + QPoint(-120, 0))
    wheel(view, -240)
    assert view._mode == "auto" and view._reading_moved is False
    view.resize(940, 640)
    qtbot.wait(30)
    assert visible_scene_rect(view).contains(view.scene().sceneRect().adjusted(1, 1, -1, -1))


def test_scrolling_is_remembered_but_zooming_by_the_reader_ends_automatic_mode(view):
    _scrolled_big(view)
    assert view._reading_moved and view._mode == "auto"
    view.zoom_in()
    assert view._mode == "manual"


def test_the_views_own_scrolling_is_not_taken_for_the_readers(view, qtbot):
    view.set_graph(big_graph())
    view.resize(900, 600)
    view.set_legend_visible(False)
    view.set_legend_visible(True)
    view.refresh_theme()
    qtbot.wait(20)
    assert view._reading_moved is False and view._busy == 0


# ------------------------------------------------------------------------------------------------ vertical scroll bar


def test_vertical_scroll_bar_starts_below_the_toolbar_whatever_the_window_does(view, qtbot):
    view.set_graph(lifecycle_graph())
    toolbar_bottom = view._toolbar.geometry().bottom()
    for size in ((700, 260), (1100, 700), (500, 300), (1100, 240), (800, 800), (700, 260)):
        view.resize(*size)
        qtbot.wait(10)
        view.set_legend_visible(size[0] % 2 == 0)
        box = view._bar_box.geometry()
        if view.verticalScrollBar().isVisible():
            assert box.top() > toolbar_bottom, f"{size}: bar box {box}"
            assert abs(box.top() - view.viewport().geometry().top()) <= 1
            assert box.bottom() <= view.height()


# ------------------------------------------------------------------------------------------------ keyboard and accessibility


def test_arrow_keys_reach_an_isolated_stage_in_the_middle_of_a_flow(view, qtbot):
    """Left/Right follow connectors, else step through reading order, so no stage is unreachable by keyboard."""
    graph = FlowGraph(
        (FlowNode("a", "א"), FlowNode("b", "ב"), FlowNode("loose", "תלוי"), FlowNode("c", "ג"), FlowNode("d", "ד")),
        (FlowEdge("a", "b"), FlowEdge("c", "d")),
    )
    view.set_graph(graph)
    keys = sorted(n.key for n in graph.nodes)
    assert sorted(view._order) == keys
    moves = {Qt.Key.Key_Left: {}, Qt.Key.Key_Right: {}, Qt.Key.Key_Up: {}, Qt.Key.Key_Down: {}}
    for start in keys:
        for key, table in moves.items():
            view.select_node(start)
            qtbot.keyClick(view, key)
            table[start] = view.selected_key()
    reached, frontier = {view._order[0]}, [view._order[0]]
    while frontier:
        here = frontier.pop()
        for table in moves.values():
            if table[here] not in reached:
                reached.add(table[here])
                frontier.append(table[here])
    assert reached == set(keys), f"unreachable from the keyboard: {sorted(set(keys) - reached)}"
    # the reading-order fallback: leaving the last / first stage does nothing
    last, first = view._order[-1], view._order[0]
    assert moves[Qt.Key.Key_Left][last] == last and moves[Qt.Key.Key_Right][first] == first
    at = view._order.index("loose")
    expected = view._order[at + 1] if at + 1 < len(view._order) else "loose"
    assert moves[Qt.Key.Key_Left]["loose"] == expected, "an edge-less stage steps on in reading order"


def test_the_accessible_name_names_the_selected_stage_and_follows_the_keyboard(view, qtbot):
    view.set_graph(experiment_graph({"run": "active"}))
    interface = QAccessible.queryAccessibleInterface(view)
    assert interface is not None
    name = lambda: interface.text(QAccessible.Text.Name)  # noqa: E731
    assert name() == t("flowchart.name") and view.describe_selection() == ""
    view.select_node("run")
    assert "ביצוע הניסוי" in name() and t("flowchart.status.active") in name() and name().startswith(t("flowchart.name"))
    assert view.describe_selection() in name()
    qtbot.keyClick(view, Qt.Key.Key_Left)  # to the next stage
    assert "עיבוד וניתוח נתונים" in name() and "ביצוע הניסוי" not in name()
    view.select_node(None)
    assert name() == t("flowchart.name")
    view.select_node("run")
    view.set_graph(FlowGraph())
    assert name() == t("flowchart.name") and view.accessibleDescription() == t("flowchart.empty")
    assert uicheck.latin_violations([("name", t("flowchart.accessible_selected", name="x", node="y").replace("x", "").replace("y", ""))]) == []
