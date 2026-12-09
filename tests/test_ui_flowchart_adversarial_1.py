"""Adversarial tests for FlowchartView, lens 1: behaviour and robustness under a hostile, hurried user.

Written by an independent reviewer. Strategy: drive the real widget with scripted input (rapid clicks, double
clicks, Enter / Esc inside a dialog, press-then-replace-data, re-entrant slots, a slot that raises, Tab focus),
feed it hostile data (bidi marks, 5000-character words, markup, braces, line breaks, 500 branches), push it to odd
window sizes, and attack ``export_png`` with bad destinations.

The widget has no session, no service calls and no modal dialogs of its own, so the "read-only session" and
"errors shown inline" items of the lens do not apply to it; the equivalent here is that nothing may open a modal
(every dialog entry point is booby-trapped below) and that failures surface as ``RMError`` / ``ValidationError``.

Tests under "KNOWN DEFECTS" fail until the implementation is fixed; each one carries a comment that says why the
expectation is right and what a correct implementation must do. Every other test passes today and stays as a
regression guard. A watchdog kills the process if any test hangs (they must not).
"""

from __future__ import annotations

import faulthandler
import time

import pytest
from helpers_flowchart import big_graph, chain, experiment_graph, lane_conflicts, layout_violations
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt, QUrl
from PySide6.QtGui import QColor, QHelpEvent, QImage, QMouseEvent, QWheelEvent
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFileDialog,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPushButton,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from researchmanager.errors import RMError, ValidationError
from researchmanager.ui import dialogs, icons, theme
from researchmanager.ui.widgets import flowchart as fc
from researchmanager.ui.widgets.flow_model import FlowEdge, FlowGraph, FlowNode
from researchmanager.ui.widgets.flowchart import FlowchartView

LEFT = Qt.MouseButton.LeftButton
CTRL = Qt.KeyboardModifier.ControlModifier


# ------------------------------------------------------------------------------------------------ fixtures


@pytest.fixture(autouse=True)
def guards(monkeypatch):
    """No hang (watchdog) and no real modal dialog (every entry point raises instead of blocking)."""
    faulthandler.dump_traceback_later(240, exit=True)

    def boom(*_a, **_k):
        raise AssertionError("a modal dialog was opened; tests must script dialogs")

    for owner, names in (
        (QDialog, ("exec",)),
        (QMessageBox, ("exec", "information", "warning", "critical", "question")),
        (QFileDialog, ("exec", "getSaveFileName", "getOpenFileName", "getExistingDirectory")),
        (QMenu, ("exec",)),
    ):
        for name in names:
            monkeypatch.setattr(owner, name, boom, raising=False)
    for name in ("confirm", "info", "warn", "choose", "show_error", "pick_save_file", "pick_open_file"):
        monkeypatch.setattr(dialogs, name, boom, raising=False)
    yield
    QToolTip.hideText()
    faulthandler.cancel_dump_traceback_later()


@pytest.fixture
def view(rtl_app, qtbot):
    v = FlowchartView()
    qtbot.addWidget(v)
    v.resize(1100, 700)
    v.show()
    qtbot.waitExposed(v)
    return v


@pytest.fixture
def make_view(rtl_app, qtbot):
    def make(graph: FlowGraph | None = None, size: tuple[int, int] = (1100, 700)) -> FlowchartView:
        v = FlowchartView()
        qtbot.addWidget(v)
        v.resize(*size)
        v.show()
        qtbot.waitExposed(v)
        if graph is not None:
            v.set_graph(graph)
        return v

    return make


# ------------------------------------------------------------------------------------------------ helpers


def visible_rect(v):
    return v.mapToScene(v.viewport().rect()).boundingRect()


def shows_everything(v) -> bool:
    return visible_rect(v).contains(v.scene().sceneRect().adjusted(1, 1, -1, -1))


def click(qtbot, v, key):
    qtbot.mouseClick(v.viewport(), LEFT, pos=v.node_view_center(key))


def wheel(v, delta, modifiers=Qt.KeyboardModifier.NoModifier, pos=QPoint(400, 300)):
    event = QWheelEvent(
        QPointF(pos), QPointF(v.viewport().mapToGlobal(pos)), QPoint(0, 0), QPoint(0, delta),
        Qt.MouseButton.NoButton, modifiers, Qt.ScrollPhase.NoScrollPhase, False,
    )
    QApplication.sendEvent(v.viewport(), event)


def mouse(v, kind: QEvent.Type, pos: QPoint) -> None:
    """Send one raw mouse event to the viewport (QTest's mouseDClick only sends the double-click event)."""
    held = Qt.MouseButton.NoButton if kind == QEvent.Type.MouseButtonRelease else LEFT
    event = QMouseEvent(kind, QPointF(pos), QPointF(v.viewport().mapToGlobal(pos)), LEFT, held, Qt.KeyboardModifier.NoModifier)
    QApplication.sendEvent(v.viewport(), event)


def tip_label():
    for w in QApplication.allWidgets():
        if w.metaObject().className() == "QTipLabel" and w.isVisible():
            return w
    return None


def hover(v, key):
    pos = v.node_view_center(key)
    QApplication.sendEvent(v.viewport(), QHelpEvent(QEvent.Type.ToolTip, pos, v.viewport().mapToGlobal(pos)))


# ================================================================================================ KNOWN DEFECTS


def test_KNOWN_DEFECT_node_tooltip_shows_user_text_literally_never_as_html(view, tmp_path):
    """A stage label is user (or imported-file) text. Qt auto-detects rich text in tooltips when the text starts
    with a known tag, so a label such as ``<img src="file:///...">`` makes the tooltip load and draw a file from
    disk (and, with a UNC path, touch the network share), and ``<b>`` formats the text. A correct widget shows
    the label verbatim (escape it, or make sure it can never start like markup)."""
    picture = tmp_path / "pic.png"
    image = QImage(220, 300, QImage.Format.Format_RGB32)
    image.fill(QColor("red"))
    assert image.save(str(picture))
    uri = QUrl.fromLocalFile(str(picture)).toString()

    view.set_graph(FlowGraph((FlowNode("plain", f"x {uri}"),)))  # control: same characters, not markup
    hover(view, "plain")
    control = tip_label()
    assert control is not None, "the harness could not show a tooltip"
    plain_height = control.sizeHint().height()
    assert plain_height < 100
    QToolTip.hideText()

    view.set_graph(FlowGraph((FlowNode("evil", f'<img src="{uri}">'),)))
    hover(view, "evil")
    evil = tip_label()
    assert evil is not None
    assert evil.sizeHint().height() < 100, "the tooltip rendered the label as HTML and loaded a local file"


def test_KNOWN_DEFECT_edge_label_tooltip_shows_user_text_literally(view, tmp_path):
    """Same defect on the edge-label pill: its tooltip is the full (elided) label text, which starts with user text."""
    picture = tmp_path / "pic.png"
    image = QImage(220, 300, QImage.Format.Format_RGB32)
    image.fill(QColor("red"))
    assert image.save(str(picture))
    uri = QUrl.fromLocalFile(str(picture)).toString()

    def pill_tooltip_height(label: str) -> int:
        view.set_graph(FlowGraph((FlowNode("a", "א"), FlowNode("b", "ב")), (FlowEdge("a", "b", "branch", label),)))
        pill = next(i for i in view.scene().items() if isinstance(i, fc._LabelItem))
        assert pill.toolTip(), "an elided label keeps its full text in the tooltip"
        pos = view.mapFromScene(pill.sceneBoundingRect().center())
        QApplication.sendEvent(view.viewport(), QHelpEvent(QEvent.Type.ToolTip, pos, view.viewport().mapToGlobal(pos)))
        tip = tip_label()
        assert tip is not None, "the harness could not show a tooltip"
        height = tip.sizeHint().height()
        QToolTip.hideText()
        return height

    assert pill_tooltip_height(f"x {uri}") < 100  # control: same characters, not markup
    assert pill_tooltip_height(f'<img src="{uri}">') < 100, "the tooltip rendered the edge label as HTML"


def test_KNOWN_DEFECT_edge_labels_and_sublabels_with_line_breaks_are_not_silently_truncated(view):
    """Only the middle line of a multi-line edge label / sublabel is painted (the pill and the footer are one line
    high and the text is centred), so the diagram shows 'לא' for a label whose text is 'כן / לא / אולי' (verified by
    rendering). Node labels are normalised by ``wrap_label``; edge labels and sublabels must be too (or the pill must
    grow to hold every line)."""
    graph = FlowGraph(
        (FlowNode("a", "שלב א", sublabel="שורה ראשונה\nשורה שנייה"), FlowNode("b", "שלב ב")),
        (FlowEdge("a", "b", "branch", "כן\nלא\nאולי"),),
    )
    view.set_graph(graph)
    text = view._measured.label_texts[0]
    height = view._measured.label_sizes[0][1]
    assert height >= (text.count("\n") + 1) * view._style.eh, "edge label is painted on several lines in a one-line pill"
    assert "\n" not in view._node_items["a"]._content.footer, "the one-line footer would show only its middle line"


def test_KNOWN_DEFECT_arrow_navigation_in_a_fully_visible_diagram_keeps_the_automatic_fit(make_view, qtbot):
    """Keyboard navigation to a node at the border of a diagram that already fits entirely asks the view to scroll
    by a few pixels (the reveal margin is larger than the scene margin). The request cannot scroll anything but it
    silently switches the zoom mode from 'auto' to 'manual', so the diagram no longer follows the window: after a
    shrink it is cut off. Navigation that does not scroll must not change the zoom mode."""
    control, navigated = make_view(experiment_graph()), make_view(experiment_graph())
    assert shows_everything(navigated)
    for key in (Qt.Key.Key_End, Qt.Key.Key_Home, Qt.Key.Key_Left, Qt.Key.Key_Right):
        qtbot.keyClick(navigated, key)
    for v in (control, navigated):
        v.resize(940, 640)
    qtbot.wait(30)
    assert shows_everything(control), "scenario check: an untouched view re-fits after the shrink"
    assert shows_everything(navigated), "arrow keys switched the view to manual zoom: it no longer re-fits"


def test_KNOWN_DEFECT_scrollbar_position_survives_a_window_resize(view, qtbot):
    """Scrolling with the scrollbar (or the horizontal wheel / touch-pad, which Qt handles itself) leaves the zoom
    mode on 'auto', and every resize in that mode jumps back to the start of the flow. A splitter drag in the
    hosting page therefore throws the reader from stage 30 back to stage 1 on every pixel."""
    view.set_graph(big_graph())
    bar = view.horizontalScrollBar()
    assert bar.maximum() > bar.minimum()
    bar.setValue((bar.minimum() + bar.maximum()) // 2)
    before = view.mapToScene(view.viewport().rect().center()).x()
    start = view.scene().sceneRect().right() - view.viewport().width() / 2
    assert abs(before - start) > 1000, "scenario check: the view really is scrolled away from the start"
    view.resize(1090, 700)
    qtbot.wait(30)
    after = view.mapToScene(view.viewport().rect().center()).x()
    assert abs(after - before) < 200


def test_KNOWN_DEFECT_refreshing_the_same_graph_keeps_the_reading_position(view):
    """A status refresh pushes the same diagram again (``set_graph``); in 'auto' mode that re-centres on the start
    of the flow even though the reader had scrolled (see the resize test for the cause)."""
    view.set_graph(big_graph())
    bar = view.horizontalScrollBar()
    bar.setValue((bar.minimum() + bar.maximum()) // 2)
    before = view.mapToScene(view.viewport().rect().center()).x()
    view.set_graph(big_graph())
    after = view.mapToScene(view.viewport().rect().center()).x()
    assert abs(after - before) < 200


def test_KNOWN_DEFECT_select_node_reveals_a_node_outside_the_window(view):
    """The documented public behaviour of ``select_node`` is 'programmatic selection (reveals the node)'. The
    lifecycle screen will select the active stage of a long process; if it is out of view the user sees nothing."""
    view.set_graph(big_graph())
    assert not visible_rect(view).contains(view.node_rect("n55").center()), "scenario check: n55 starts off screen"
    view.select_node("n55")
    assert visible_rect(view).contains(view.node_rect("n55").center())


def test_KNOWN_DEFECT_a_click_needs_press_and_release_on_the_same_node(view, qtbot):
    """Press on a stage, the hosting page refreshes the data (another window changed it) so a different stage now
    lies under the pointer, release: the widget reports a click on a node the user never pressed. A click is
    press and release on the same node (the node under the press must be remembered, not the position)."""
    clicked: list[str] = []
    view.node_clicked.connect(clicked.append)
    view.set_graph(FlowGraph((FlowNode("old", "ישן"),)))
    pos = view.node_view_center("old")
    qtbot.mousePress(view.viewport(), LEFT, pos=pos)
    view.set_graph(FlowGraph((FlowNode("new", "חדש"),)))
    assert view.node_rect("new").contains(view.mapToScene(pos)), "scenario check: the new node lies under the pointer"
    qtbot.mouseRelease(view.viewport(), LEFT, pos=pos)
    assert clicked == []


def test_KNOWN_DEFECT_arrow_keys_reach_every_node_of_a_graph_without_edges(view, qtbot):
    """A fresh workflow with stages but no transitions yet is laid out as one row in list order, yet the arrow keys
    only follow edges, so the middle stages cannot be reached from the keyboard at all (only Home / End work)."""
    view.set_graph(FlowGraph(tuple(FlowNode(f"s{i}", f"שלב {i}") for i in range(4))))
    view.select_node("s0")
    visited = ["s0"]
    for _ in range(6):
        qtbot.keyClick(view, Qt.Key.Key_Left)
        if view.selected_key() != visited[-1]:
            visited.append(view.selected_key())
    assert visited == ["s0", "s1", "s2", "s3"]


def test_KNOWN_DEFECT_zoom_input_on_an_empty_view_does_not_pin_the_zoom_of_the_next_diagram(view, qtbot):
    """The toolbar disables its zoom buttons while there is nothing to show, but Ctrl+plus and Ctrl+wheel still
    change the state: the next diagram then opens at 173 % in manual mode instead of fitting the window."""
    for _ in range(3):
        qtbot.keyClick(view, Qt.Key.Key_Plus, CTRL)
    wheel(view, 120, CTRL)
    view.set_graph(experiment_graph())
    assert view.zoom_factor() <= 1.0
    assert shows_everything(view)


# ================================================================================================ clicks, keys, focus


def test_hurried_clicking_reports_every_click_in_order_and_keeps_one_selection(view, qtbot):
    view.set_graph(experiment_graph())
    clicked: list[str] = []
    selections: list = []
    view.node_clicked.connect(clicked.append)
    view.selection_changed.connect(selections.append)
    keys = [n.key for n in experiment_graph().nodes]
    sequence = [keys[i % len(keys)] for i in range(120)]
    for key in sequence:
        click(qtbot, view, key)
    assert clicked == sequence
    assert view.selected_key() == sequence[-1]
    assert sum(item.marked() for item in view._node_items.values()) == 1
    assert selections[-1] == sequence[-1]


def test_real_double_click_sequence_reports_one_click_and_never_raises(view, qtbot):
    """A real double click is press, release, double-click event, release: one report, selection intact."""
    view.set_graph(experiment_graph())
    clicked: list[str] = []
    view.node_clicked.connect(clicked.append)
    pos = view.node_view_center("run")
    mouse(view, QEvent.Type.MouseButtonPress, pos)
    mouse(view, QEvent.Type.MouseButtonRelease, pos)
    mouse(view, QEvent.Type.MouseButtonDblClick, pos)
    mouse(view, QEvent.Type.MouseButtonRelease, pos)
    assert clicked == ["run"] and view.selected_key() == "run"
    assert view._press is None and not view._dragged
    click(qtbot, view, "plan")
    assert clicked == ["run", "plan"]


def test_press_drag_release_far_outside_the_window_pans_without_a_click_and_resets_the_cursor(view, qtbot):
    view.set_graph(big_graph())
    clicked: list[str] = []
    view.node_clicked.connect(clicked.append)
    start = view.node_view_center("n0")
    qtbot.mousePress(view.viewport(), LEFT, pos=start)
    qtbot.mouseMove(view.viewport(), start + QPoint(-300, 0))
    qtbot.mouseMove(view.viewport(), QPoint(-4000, -4000))
    qtbot.mouseRelease(view.viewport(), LEFT, pos=QPoint(-4000, -4000))
    assert clicked == [] and view._press is None and not view._dragged
    assert view.viewport().cursor().shape() != Qt.CursorShape.ClosedHandCursor


def test_a_slot_that_raises_does_not_wedge_the_mouse_state(view, qtbot):
    view.set_graph(experiment_graph())

    def bad(_key):
        raise RuntimeError("slot failure")

    view.node_clicked.connect(bad)
    with qtbot.capture_exceptions() as caught:
        click(qtbot, view, "run")
    assert len(caught) == 1
    assert view._press is None and view.selected_key() == "run"
    view.node_clicked.disconnect(bad)
    seen: list[str] = []
    view.node_clicked.connect(seen.append)
    click(qtbot, view, "plan")
    assert seen == ["plan"]


def test_reentrant_slots_that_replace_the_graph_or_clear_the_selection_do_not_crash(view, qtbot):
    view.set_graph(experiment_graph())
    log: list = []

    def on_click(key):
        log.append(("click", key))
        view.set_graph(chain(3))  # the node that was clicked no longer exists

    def on_selection(key):
        log.append(("sel", key))

    view.selection_changed.connect(on_selection)
    view.node_clicked.connect(on_click)
    click(qtbot, view, "verify")
    assert view.graph().nodes[0].key == "n0" and view.selected_key() is None
    assert ("click", "verify") in log and log[-1] == ("sel", None)
    view.node_clicked.disconnect(on_click)

    def reselect(key):
        if key is not None:
            view.select_node(None)  # a slot that immediately clears the selection it was told about

    view.selection_changed.connect(reselect)
    view.select_node("n1")
    assert view.selected_key() is None
    qtbot.keyClick(view, Qt.Key.Key_Return)  # nothing selected: nothing reported
    assert [e for e in log if e[0] == "click"] == [("click", "verify")]


def test_stale_selection_is_dropped_once_and_enter_cannot_report_a_vanished_node(view, qtbot):
    view.set_graph(experiment_graph())
    view.select_node("report")
    seen: list = []
    clicked: list[str] = []
    view.selection_changed.connect(seen.append)
    view.node_clicked.connect(clicked.append)
    view.set_graph(chain(4))  # another window removed the node
    assert view.selected_key() is None and seen == [None]
    for press in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
        qtbot.keyClick(view, press)
    assert clicked == []
    qtbot.keyClick(view, Qt.Key.Key_Right)  # navigation restarts from the first stage
    assert view.selected_key() == "n0"
    view.set_graph(chain(4))  # same keys again: the selection survives silently
    assert view.selected_key() == "n0" and seen == [None, "n0"]


def test_press_and_release_on_a_node_that_survives_a_refresh_is_still_a_click(view, qtbot):
    view.set_graph(experiment_graph())
    clicked: list[str] = []
    view.node_clicked.connect(clicked.append)
    pos = view.node_view_center("run")
    qtbot.mousePress(view.viewport(), LEFT, pos=pos)
    view.set_graph(experiment_graph({"run": "active"}))  # same keys, new statuses
    qtbot.mouseRelease(view.viewport(), LEFT, pos=view.node_view_center("run"))
    assert clicked == ["run"]


def test_escape_closes_a_hosting_dialog_and_enter_without_selection_reaches_its_default_button(rtl_app, qtbot):
    def host():
        dialog = QDialog()
        layout = QVBoxLayout(dialog)
        flow = FlowchartView()
        ok = QPushButton("x")
        ok.setDefault(True)
        ok.clicked.connect(dialog.accept)
        layout.addWidget(flow)
        layout.addWidget(ok)
        qtbot.addWidget(dialog)
        dialog.resize(900, 600)
        dialog.show()
        qtbot.waitExposed(dialog)
        flow.set_graph(experiment_graph())
        flow.setFocus()
        return dialog, flow

    dialog, flow = host()
    qtbot.keyClick(flow, Qt.Key.Key_Escape)
    assert not dialog.isVisible()

    dialog, flow = host()
    qtbot.keyClick(flow, Qt.Key.Key_Return)  # nothing selected: the view lets the dialog have the key
    assert not dialog.isVisible() and dialog.result() == QDialog.DialogCode.Accepted

    dialog, flow = host()
    flow.select_node("run")
    clicked: list[str] = []
    flow.node_clicked.connect(clicked.append)
    qtbot.keyClick(flow, Qt.Key.Key_Return)  # a selected stage consumes Enter: the dialog stays open
    assert clicked == ["run"] and dialog.isVisible()


def test_tab_and_backtab_never_trap_focus_in_the_view(rtl_app, qtbot):
    window = QWidget()
    layout = QVBoxLayout(window)
    first, flow, last = QLineEdit(), FlowchartView(), QLineEdit()
    for w in (first, flow, last):
        layout.addWidget(w)
    qtbot.addWidget(window)
    window.resize(900, 700)
    window.show()
    qtbot.waitExposed(window)
    flow.set_graph(experiment_graph())
    window.activateWindow()
    flow.setFocus()
    qtbot.waitUntil(lambda: QApplication.focusWidget() is not None, timeout=3000)
    reached = set()
    for key in (Qt.Key.Key_Tab,) * 8 + (Qt.Key.Key_Backtab,) * 8:
        focused = QApplication.focusWidget()
        assert focused is not None  # (sending a key to None would crash PySide)
        qtbot.keyClick(focused, key)
        reached.add(QApplication.focusWidget())
    assert first in reached and last in reached


def test_modifier_combinations_and_unknown_keys_are_harmless(view, qtbot):
    view.set_graph(experiment_graph())
    view.select_node("run")
    mods = (
        Qt.KeyboardModifier.NoModifier, Qt.KeyboardModifier.ShiftModifier, Qt.KeyboardModifier.AltModifier,
        CTRL, CTRL | Qt.KeyboardModifier.ShiftModifier, Qt.KeyboardModifier.KeypadModifier,
    )
    keys = [
        Qt.Key.Key_Left, Qt.Key.Key_Right, Qt.Key.Key_Up, Qt.Key.Key_Down, Qt.Key.Key_Home, Qt.Key.Key_End,
        Qt.Key.Key_PageUp, Qt.Key.Key_PageDown, Qt.Key.Key_Escape, Qt.Key.Key_Delete, Qt.Key.Key_F5, Qt.Key.Key_Tab,
        Qt.Key.Key_Plus, Qt.Key.Key_Minus, Qt.Key.Key_0, Qt.Key.Key_A,
    ]
    for mod in mods:
        for key in keys:
            qtbot.keyClick(view, key, mod)
    assert fc.ZOOM_MIN <= view.zoom_factor() <= fc.ZOOM_MAX
    assert view.selected_key() is None or view.selected_key() in view._node_items


# ================================================================================================ hostile data


HOSTILE_TEXTS = [
    "‏‎‫‮‬",  # only bidi controls
    "‮שלום‬ abc ⁧עברית⁩",  # override / isolate
    "א" * 5000,  # one enormous word
    "מילה " * 4000,  # enormous label of short words
    "😀" * 60,  # astral code points
    "בְּ" * 300,  # niqqud / dagesh heavy
    "&amp; <u>x</u> %s %d {0} {x}",  # markup and format characters
    " ",
    "",
    "ניסוי PCR 2 — שלב Ω",  # mixed scripts
]


def hostile_graph() -> FlowGraph:
    nodes = tuple(FlowNode(f"k{i}", text, "decision" if i % 4 == 3 else "stage") for i, text in enumerate(HOSTILE_TEXTS))
    edges = tuple(FlowEdge(f"k{i}", f"k{i + 1}", "branch", HOSTILE_TEXTS[(i * 3) % len(HOSTILE_TEXTS)]) for i in range(len(nodes) - 1))
    edges += (FlowEdge("k9", "k0", "rework", HOSTILE_TEXTS[2]), FlowEdge("k5", "k5", "reopen", HOSTILE_TEXTS[1]))
    return FlowGraph(nodes, edges)


def test_hostile_labels_lay_out_paint_describe_and_export(view, tmp_path):
    graph = hostile_graph()
    start = time.perf_counter()
    view.set_graph(graph)
    view.grab()
    assert time.perf_counter() - start < 5
    assert layout_violations(view.layout_result()) == [] and lane_conflicts(view.layout_result()) == []
    st, m = view._style, view._measured.metrics
    for node in graph.nodes:
        content = view._measured.contents[node.key]
        assert len(content.lines) <= 2
        avail = fc._text_avail(node.kind, m.node_w)
        assert all(st.fm_label.horizontalAdvance(line) <= avail + 1 for line in content.lines), node.key
    lines = view.describe()
    assert len(lines) == len(graph.nodes) + len(graph.edges)
    assert any("{0} {x}" in line for line in lines)  # braces are shown literally
    target = tmp_path / "hostile.png"
    view.export_png(target)
    assert QImage(str(target)).width() > 0 and [p.name for p in tmp_path.iterdir()] == ["hostile.png"]


def test_label_text_keeps_the_original_characters_in_tooltips_and_description(view):
    marks = "‏שלב‎"
    view.set_graph(FlowGraph((FlowNode("a", marks, tooltip="‫הסבר‬"), FlowNode("b", "ב"))))
    assert marks in view._node_items["a"].toolTip() and "‫הסבר‬" in view._node_items["a"].toolTip()
    assert any(marks in line for line in view.describe())


def test_five_hundred_branches_lay_out_fast_and_the_keyboard_walks_them_in_order(view, qtbot):
    children = [FlowNode(f"c{i}", f"ענף {i}") for i in range(500)]
    graph = FlowGraph((FlowNode("root", "שורש", "decision"), *children), tuple(FlowEdge("root", c.key, "branch") for c in children))
    start = time.perf_counter()
    view.set_graph(graph)
    view.grab()
    assert time.perf_counter() - start < 5
    assert len(view._node_items) == 501
    assert layout_violations(view.layout_result()) == []
    view.select_node("c0")
    order = ["c0"]
    for _ in range(499):
        qtbot.keyClick(view, Qt.Key.Key_Down)
        order.append(view.selected_key())
    assert order == [c.key for c in children]
    assert visible_rect(view).contains(view.node_rect("c499").center())
    qtbot.keyClick(view, Qt.Key.Key_Down)
    assert view.selected_key() == "c499"
    assert len(view.describe()) == 501 + 500


def test_five_hundred_stage_chain_is_navigable_and_zoom_stays_in_limits(view, qtbot):
    view.set_graph(chain(500))
    view.fit_to_window()
    assert view.zoom_factor() == fc.ZOOM_MIN  # cannot fit 90 000 px; clamps instead of going below the limit
    view.reset_zoom()
    qtbot.keyClick(view, Qt.Key.Key_End)
    assert view.selected_key() == "n499" and visible_rect(view).contains(view.node_rect("n499").center())
    qtbot.keyClick(view, Qt.Key.Key_Home)
    assert view.selected_key() == "n0" and visible_rect(view).contains(view.node_rect("n0").center())


def test_replacing_the_graph_hundreds_of_times_leaks_no_scene_items(view):
    sizes = []
    for i in range(240):
        view.set_graph(chain(2 + i % 7) if i % 3 else experiment_graph())
        if i >= 6:
            sizes.append(len(view.scene().items()))
    view.set_graph(FlowGraph())
    assert view.scene().items() == [] and view._node_items == {}
    view.set_graph(experiment_graph())
    fresh = len(view.scene().items())
    view.set_graph(experiment_graph())
    assert len(view.scene().items()) == fresh
    assert max(sizes) < 200  # bounded by the largest graph used, not by the number of calls


def test_wheel_and_zoom_spam_stays_inside_the_limits(view):
    view.set_graph(experiment_graph())
    for delta in (0, 1, -1, 7, 120, -120, 3600, -3600, 32767, -32768):
        for mods in (Qt.KeyboardModifier.NoModifier, CTRL):
            wheel(view, delta, mods)
            assert fc.ZOOM_MIN <= view.zoom_factor() <= fc.ZOOM_MAX
    seen = []
    view.zoom_changed.connect(seen.append)
    for _ in range(300):
        view.zoom_in()
    for _ in range(600):
        view.zoom_out()
    assert seen and all(fc.ZOOM_MIN <= z <= fc.ZOOM_MAX for z in seen)
    assert view.zoom_factor() == fc.ZOOM_MIN and view.transform().m11() == pytest.approx(fc.ZOOM_MIN)


def test_extreme_window_sizes_and_hide_show_cycles_never_raise(view, qtbot):
    view.set_graph(experiment_graph())
    for w, h in ((1, 1), (50, 30), (200, 41), (10, 700), (1100, 10), (3000, 40), (280, 160), (1100, 700)):
        view.resize(w, h)
        qtbot.wait(5)
        view.fit_to_window()
        view.reset_zoom()
        view.zoom_in()
        view.set_graph(experiment_graph({"run": "active"}))
        view.select_node("run")
    view.hide()
    view.set_graph(chain(3))
    view.show()
    qtbot.waitExposed(view)
    view.set_graph(FlowGraph())
    view.resize(60, 45)
    qtbot.wait(5)
    assert view._empty.isVisible()
    view.grab()


def test_theme_flips_keep_selection_zoom_and_legend(view, rtl_app):
    view.set_graph(experiment_graph({"run": "active"}))
    view.select_node("run")
    view.zoom_in()
    view.set_legend_visible(False)
    zoom = view.zoom_factor()
    try:
        for name in ("dark", "light", "dark", "light", "dark"):
            theme.apply_theme(rtl_app, name)
            icons.clear_cache()
            view.refresh_theme()
            assert view.selected_key() == "run" and view._node_items["run"].marked()
            assert view.zoom_factor() == zoom and not view.legend_visible()
            assert view.backgroundBrush().color().name() == QColor(theme.current().bg).name()
    finally:
        theme.apply_theme(rtl_app, "light")
        icons.clear_cache()


# ================================================================================================ export attacks


def leftovers(folder):
    return sorted(p.name for p in folder.rglob("*"))


def test_export_to_a_directory_a_too_long_name_or_a_locked_file_fails_cleanly(view, tmp_path):
    view.set_graph(experiment_graph())
    folder = tmp_path / "already-a-folder.png"
    folder.mkdir()
    with pytest.raises(RMError) as info:
        view.export_png(folder)
    assert info.value.code == "flowchart_export_failed"
    with pytest.raises(RMError):
        view.export_png(tmp_path / ("ארוך" * 80 + ".png"))
    locked = tmp_path / "locked.png"
    locked.write_bytes(b"precious")
    with open(locked, "rb") as handle:  # another program has the old export open
        with pytest.raises(RMError) as info:
            view.export_png(locked)
        assert str(locked) in info.value.user_message() or "locked.png" in info.value.user_message()
        assert handle.read() == b"precious"
    assert leftovers(tmp_path) == ["already-a-folder.png", "locked.png"]
    assert locked.read_bytes() == b"precious"


def test_export_twice_and_over_itself_is_stable_and_leaves_no_partial_files(view, tmp_path):
    view.set_graph(experiment_graph())
    target = tmp_path / "תרשים # % & ; = + 1.png"
    view.export_png(target)
    first = target.read_bytes()
    view.export_png(str(target))
    assert target.read_bytes() == first
    assert leftovers(tmp_path) == [target.name]


def test_export_of_an_empty_view_and_of_a_replaced_graph_follow_the_current_graph(view, tmp_path):
    with pytest.raises(ValidationError) as info:
        view.export_png(tmp_path / "empty.png")
    assert info.value.code == "flowchart_empty"
    view.set_graph(chain(2))
    small = tmp_path / "small.png"
    view.export_png(small)
    view.set_graph(experiment_graph())
    large = tmp_path / "large.png"
    view.export_png(large)
    assert QImage(str(large)).width() > QImage(str(small)).width()
    view.set_graph(FlowGraph())
    with pytest.raises(ValidationError):
        view.export_png(tmp_path / "again.png")
    assert leftovers(tmp_path) == ["large.png", "small.png"]


def test_export_keeps_selection_zoom_and_scroll_of_the_live_view(view, tmp_path):
    view.set_graph(big_graph())
    view.select_node("n3")
    bar = view.horizontalScrollBar()
    bar.setValue(bar.maximum() // 2)
    zoom, scroll = view.zoom_factor(), bar.value()
    view.export_png(tmp_path / "x.png")
    assert view.selected_key() == "n3" and view._node_items["n3"].marked()
    assert view.zoom_factor() == zoom and bar.value() == scroll
