"""Adversarial review, lens 2 of 2 (visual, Hebrew and accessibility audit) of the FlowchartView widget.

Every test here was written after rendering the widget (light and dark, 100/125/150 % scale, 740x510, 1100x700 and
1920x1080) and looking at the screenshots. Tests that fail on the current implementation document a real defect:

* ``test_vertical_scrollbar_does_not_run_through_the_toolbar_strip``: the scroll bar spans the toolbar strip and
  covers the legend toggle button.
* ``test_legend_sample_of_a_stage_is_a_rounded_rectangle_not_an_oval``: the legend draws a stage as an oval that is
  almost the same pill as "start".
* ``test_edge_label_never_sits_on_another_connector``: in a three-way fan the label of one branch lies on the
  connector of a sibling branch (misleading attribution).

The remaining tests are guards for things that were checked and found correct (tab order, accessible names, hit
targets, contrast, colour-independent meaning, Hebrew-only painted text, tooltips for elided text, theme switching,
PNG export margins, focus visibility, minimum size).
"""

from __future__ import annotations

import pytest
import uicheck
from helpers_flowchart import big_graph, experiment_graph, lifecycle_graph
from PySide6.QtCore import QPoint, QRect, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import QApplication, QLineEdit, QVBoxLayout, QWidget

from researchmanager.ui import icons, theme
from researchmanager.ui.widgets import flowchart as fc
from researchmanager.ui.widgets.flow_model import (
    EDGE_KINDS,
    NODE_KINDS,
    NODE_STATUSES,
    FlowEdge,
    FlowGraph,
    FlowNode,
)
from researchmanager.ui.widgets.flowchart import FlowchartView


def node(key, label, kind="stage", status=None, sub=""):
    return FlowNode(key, label, kind, status, sub)


@pytest.fixture
def make_view(rtl_app, qtbot):
    """Factory: a shown FlowchartView of the given size and graph (closed by qtbot)."""

    def _make(graph, width=1100, height=700):
        view = FlowchartView()
        qtbot.addWidget(view)
        view.set_graph(graph)
        view.resize(width, height)
        view.show()
        qtbot.waitExposed(view)
        rtl_app.processEvents()
        return view

    return _make


@pytest.fixture
def dark_theme(rtl_app):
    """Switch the whole application to the dark theme for one test and always switch back to light."""
    theme.apply_theme(rtl_app, "dark")
    icons.clear_cache()
    try:
        yield theme.DARK
    finally:
        theme.apply_theme(rtl_app, "light")
        icons.clear_cache()
        rtl_app.processEvents()


def shown_host(qtbot, *widgets, width=900, height=700) -> QWidget:
    """A top-level window stacking *widgets*, shown and made the active window (needed for real focus handling)."""
    host = QWidget()
    layout = QVBoxLayout(host)
    for w in widgets:
        layout.addWidget(w)
    qtbot.addWidget(host)
    host.resize(width, height)
    host.show()
    qtbot.waitExposed(host)
    host.activateWindow()
    QApplication.processEvents()
    return host


def focus(widget: QWidget) -> None:
    widget.setFocus(Qt.FocusReason.TabFocusReason)
    QApplication.processEvents()
    assert QApplication.focusWidget() is widget, "precondition: the widget must really hold the keyboard focus"


def press(qtbot, key) -> QWidget:
    """Send *key* to the focus widget and return the widget that has the focus afterwards."""
    current = QApplication.focusWidget()
    assert current is not None, "nothing has the keyboard focus"
    qtbot.keyClick(current, key)
    QApplication.processEvents()
    return QApplication.focusWidget()


# ------------------------------------------------------------------------------------------------ graphs


def decision_fan_graph() -> FlowGraph:
    """Approve / reject / need-more-information: the three-way decision from the spec, rejoining at the end."""
    nodes = (
        node("s", "הגשת בקשה", "start"),
        node("rev", "בדיקת הבקשה"),
        node("d", "האם הבקשה אושרה?", "decision"),
        node("ap", "אישור סופי"),
        node("rj", "דחייה ותיעוד"),
        node("hold", "המתנה למידע נוסף"),
        node("e", "סגירה", "end"),
    )
    edges = (
        FlowEdge("s", "rev"),
        FlowEdge("rev", "d"),
        FlowEdge("d", "ap", "branch", "אושר"),
        FlowEdge("d", "rj", "branch", "נדחה"),
        FlowEdge("d", "hold", "branch", "נדרש מידע"),
        FlowEdge("ap", "e"),
        FlowEdge("rj", "e"),
        FlowEdge("hold", "rev", "rework", "הושלם המידע"),
    )
    return FlowGraph(nodes, edges)


def decision_fan_plain_graph() -> FlowGraph:
    nodes = (
        node("s", "פתיחה", "start"),
        node("d", "מה ההחלטה?", "decision"),
        node("a", "אישור"),
        node("b", "דחייה"),
        node("c", "המתנה"),
        node("e", "סיום", "end"),
    )
    edges = (
        FlowEdge("s", "d"),
        FlowEdge("d", "a", "branch", "אושר"),
        FlowEdge("d", "b", "branch", "נדחה"),
        FlowEdge("d", "c", "branch", "הושהה"),
        FlowEdge("a", "e"),
        FlowEdge("b", "e"),
        FlowEdge("c", "e"),
    )
    return FlowGraph(nodes, edges)


def start_with_three_branches_graph() -> FlowGraph:
    nodes = (node("s", "פתיחה", "start"), node("a", "שלב א"), node("b", "שלב ב"), node("c", "שלב ג"), node("e", "סיום", "end"))
    edges = (
        FlowEdge("s", "a"),
        FlowEdge("s", "b", "branch", "מסלול ב"),
        FlowEdge("s", "c", "branch", "מסלול ג"),
        FlowEdge("a", "e"),
        FlowEdge("b", "e"),
        FlowEdge("c", "e"),
    )
    return FlowGraph(nodes, edges)


def every_kind_graph() -> FlowGraph:
    """Every node kind x every status plus every edge kind; labels and sublabels are Hebrew."""
    nodes = []
    for i, status in enumerate(NODE_STATUSES):
        nodes.append(node(f"s{i}", "שלב רגיל", "stage", status))
        nodes.append(node(f"o{i}", "שלב רשות", "optional", status))
    nodes += [node("st", "התחלה", "start", "completed"), node("en", "סיום", "end", "pending"), node("dc", "החלטה", "decision", "active", "הערה")]
    edges = [FlowEdge(a.key, b.key, EDGE_KINDS[i % len(EDGE_KINDS)], "תווית" if i % 2 else "") for i, (a, b) in enumerate(zip(nodes, nodes[1:], strict=False))]
    return FlowGraph(tuple(nodes), tuple(edges))


# ------------------------------------------------------------------------------------------------ small helpers


def contrast(a: QColor, b: QColor) -> float:
    def lum(c: QColor) -> float:
        def f(v: int) -> float:
            s = v / 255
            return s / 12.92 if s <= 0.03928 else ((s + 0.055) / 1.055) ** 2.4

        return 0.2126 * f(c.red()) + 0.7152 * f(c.green()) + 0.0722 * f(c.blue())

    hi, lo = sorted((lum(a), lum(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def border_ink(image: QImage) -> dict[str, int]:
    """Number of pixels on each outer edge of *image* that differ from the corner (background) colour."""
    bg = image.pixelColor(0, 0)
    w, h = image.width(), image.height()
    edges = {
        "top": [(x, 0) for x in range(w)],
        "bottom": [(x, h - 1) for x in range(w)],
        "left": [(0, y) for y in range(h)],
        "right": [(w - 1, y) for y in range(h)],
    }
    found = {name: sum(1 for x, y in pts if image.pixelColor(x, y) != bg) for name, pts in edges.items()}
    return {name: n for name, n in found.items() if n}


def _horizontal(p, q):
    return abs(p[1] - q[1]) < 1e-6


def _hits_interior(p, q, rect, shrink=0.5):
    x, y, w, h = rect
    x0, y0, x1, y1 = x + shrink, y + shrink, x + w - shrink, y + h - shrink
    if _horizontal(p, q):
        return y0 < p[1] < y1 and max(min(p[0], q[0]), x0) < min(max(p[0], q[0]), x1)
    return x0 < p[0] < x1 and max(min(p[1], q[1]), y0) < min(max(p[1], q[1]), y1)


def _shared_run(p, q, a, b):
    """True when the two segments lie on the same line and overlap (two connectors sharing a trunk)."""
    if _horizontal(p, q) and _horizontal(a, b) and abs(p[1] - a[1]) < 1e-6:
        return max(min(p[0], q[0]), min(a[0], b[0])) < min(max(p[0], q[0]), max(a[0], b[0]))
    if not _horizontal(p, q) and not _horizontal(a, b) and abs(p[0] - a[0]) < 1e-6:
        return max(min(p[1], q[1]), min(a[1], b[1])) < min(max(p[1], q[1]), max(a[1], b[1]))
    return False


def labels_on_foreign_edges(layout) -> list[tuple[str, str]]:
    """(label of edge, other edge) pairs where an edge label hides part of a different connector."""
    bad = []
    for edge in layout.edges:
        if edge.label_rect is None:
            continue
        own = list(zip(edge.points, edge.points[1:], strict=False))
        for other in layout.edges:
            if other.index == edge.index:
                continue
            for p, q in zip(other.points, other.points[1:], strict=False):
                if _hits_interior(p, q, edge.label_rect) and not any(_shared_run(p, q, a, b) for a, b in own):
                    bad.append((f"{edge.src}->{edge.dst} [{edge.label}]", f"{other.src}->{other.dst}"))
    return sorted(set(bad))


# ------------------------------------------------------------------------------------------------ DEFECT 1: scroll bar


@pytest.mark.parametrize("size", [(700, 260), (1100, 300), (960, 280)], ids=lambda s: f"{s[0]}x{s[1]}")
def test_vertical_scrollbar_does_not_run_through_the_toolbar_strip(make_view, size):
    """The toolbar lives in the viewport margin, so the vertical scroll bar (left side in RTL) must start below it.

    Defect: the bar starts at y=1 and runs along the whole toolbar strip; its thumb is painted over the left end
    of the toolbar and covers the first pixels of the legend toggle button, and the track is longer than the area
    it scrolls.
    """
    view = make_view(lifecycle_graph(), *size)
    bar = view.verticalScrollBar()
    assert bar.isVisible(), "precondition: a diagram taller than the view must show the vertical scroll bar"
    bar_rect = QRect(bar.mapTo(view, QPoint(0, 0)), bar.size())
    toolbar = view._toolbar
    legend_btn = toolbar.legend
    legend_rect = QRect(legend_btn.mapTo(view, QPoint(0, 0)), legend_btn.size())
    assert bar_rect.top() >= toolbar.geometry().bottom(), f"scroll bar {bar_rect} overlaps toolbar {toolbar.geometry()}"
    assert not bar_rect.intersects(legend_rect), f"scroll bar {bar_rect} covers the legend button {legend_rect}"


# ------------------------------------------------------------------------------------------------ DEFECT 2: legend


def _sample_rows(view: FlowchartView, kind: str) -> int:
    """Painted pixels in the first three rows of the legend sample of *kind* (a wide top edge = square corners)."""
    legend = view._legend_item
    assert legend is not None
    bg = QColor("#ff00ff")
    image = QImage(80, 40, QImage.Format.Format_RGB32)
    image.fill(bg)
    painter = QPainter(image)
    legend._paint_node_sample(painter, kind, QRectF(25, 12, 30.0, 16.0))  # box: x 25..55, y 13..27
    painter.end()
    return sum(1 for dy in range(3) for x in range(80) if image.pixelColor(x, 13 + dy) != bg)


def test_legend_sample_of_a_stage_is_a_rounded_rectangle_not_an_oval(make_view):
    """In the diagram a stage is a rounded rectangle and start/end are pills; the legend must show that difference.

    Defect: ``node_path`` uses a fixed 10 px corner radius, which on the 14 px high legend sample turns the stage
    into an oval (elliptical ends) that is almost identical to the "start" pill, so the legend does not explain the
    shapes of the diagram. A rounded rectangle has a clearly wider flat top edge than a pill.
    """
    view = make_view(lifecycle_graph())
    stage, start = _sample_rows(view, "stage"), _sample_rows(view, "start")
    assert stage >= start + 6, f"stage sample top edge {stage}px is not wider than the pill's {start}px"


# ------------------------------------------------------------------------------------------------ DEFECT 3: labels


@pytest.mark.parametrize(
    "graph",
    [decision_fan_graph, decision_fan_plain_graph, start_with_three_branches_graph],
    ids=["decision_fan_with_rework", "decision_fan_plain", "start_three_branches"],
)
def test_edge_label_never_sits_on_another_connector(make_view, graph):
    """A label is an opaque pill: put on a sibling's connector it hides it and reads as that connector's label.

    Defect (three-way fan): the pill of one branch is centred on the vertical channel of the next branch, and the
    pill of that branch lies over the final run (and the arrowhead tail) of the first.
    """
    view = make_view(graph())
    assert labels_on_foreign_edges(view.layout_result()) == []


@pytest.mark.parametrize("graph", [experiment_graph, lifecycle_graph], ids=["experiment", "lifecycle"])
def test_labels_of_the_shipped_example_graphs_stay_on_their_own_connector(make_view, graph):
    """Guard: the two graphs of the screen registry have no label over a foreign connector."""
    assert labels_on_foreign_edges(make_view(graph()).layout_result()) == []


# ------------------------------------------------------------------------------------------------ keyboard / tab order


def test_tab_order_walks_view_then_toolbar_right_to_left_and_never_traps_focus(rtl_app, qtbot):
    before, after = QLineEdit(), QLineEdit()
    view = FlowchartView()
    view.set_graph(experiment_graph())
    host = shown_host(qtbot, before, view, after)
    focus(before)
    tb = view._toolbar
    expected = [view, tb.zoom_in, tb.zoom_out, tb.fit, tb.legend, after]
    walked = [press(qtbot, Qt.Key.Key_Tab) for _ in expected]
    assert walked == expected
    # right-to-left: the first control after the diagram is the right-most one
    xs = [w.mapTo(host, QPoint(0, 0)).x() for w in (tb.zoom_in, tb.zoom_out, tb.fit, tb.legend)]
    assert xs == sorted(xs, reverse=True)
    # and Shift+Tab walks the same way back
    back = [press(qtbot, Qt.Key.Key_Backtab) for _ in expected]
    assert back == [tb.legend, tb.fit, tb.zoom_out, tb.zoom_in, view, before]


def test_tab_leaves_the_diagram_even_with_a_selected_node(rtl_app, qtbot):
    view = FlowchartView()
    view.set_graph(experiment_graph())
    host = shown_host(qtbot, view, QLineEdit())
    focus(view)
    assert host.isVisible()
    view.select_node("run")
    assert press(qtbot, Qt.Key.Key_Tab) is view._toolbar.zoom_in
    assert view.selected_key() == "run"


# ------------------------------------------------------------------------------------------------ accessibility


def test_toolbar_controls_have_hebrew_names_icons_and_comfortable_targets(make_view):
    view = make_view(experiment_graph())
    tb = view._toolbar
    for button in (tb.zoom_in, tb.zoom_out, tb.fit, tb.legend):
        assert button.accessibleName() and button.accessibleName() == button.toolTip()
        assert not button.icon().isNull()
        assert button.width() >= 28 and button.height() >= 28
        assert button.focusPolicy() & Qt.FocusPolicy.TabFocus
    assert tb.zoom_label.toolTip(), "the zoom percentage needs a description for screen readers"
    assert view.accessibleName() and view.accessibleDescription()
    assert view.focusPolicy() == Qt.FocusPolicy.StrongFocus


def test_view_exposes_the_whole_diagram_as_text_and_it_follows_set_graph(make_view):
    view = make_view(experiment_graph())
    text = view.accessibleDescription()
    for n in experiment_graph().nodes:
        assert n.label in text
    assert text.count("\n") + 1 == len(view.describe())
    view.set_graph(FlowGraph())
    assert view.accessibleDescription() == fc.t("flowchart.empty")


def test_every_string_the_widget_paints_or_exposes_is_hebrew(make_view):
    """Painted text lives in scene items, which the generic widget walker cannot see: collect it explicitly."""
    view = make_view(every_kind_graph())
    texts = [("describe", line) for line in view.describe()]
    texts += [("legend", e.text) for e in view._entries()]
    texts += [("footer", c.footer) for c in view._measured.contents.values()]
    texts += [("edge label", s) for s in view._measured.label_texts.values()]
    texts += [("item tooltip", item.toolTip()) for item in view.scene().items() if item.toolTip()]
    texts += uicheck.collect_texts(view)
    assert len(texts) > 40
    assert uicheck.latin_violations(texts) == []
    assert uicheck.direction_violations(view) == []


def test_meaning_never_relies_on_colour_alone(make_view):
    """Statuses: distinct Hebrew text and an existing icon; edge kinds: distinct dash patterns; legend lists all."""
    view = make_view(every_kind_graph())
    footers = {fc.status_text(s) for s in NODE_STATUSES}
    assert len(footers) == len(NODE_STATUSES) and "" not in footers
    icon_names = [fc.STATUS_ICONS[s] for s in NODE_STATUSES]
    assert len(set(icon_names)) == len(icon_names)
    for name in icon_names:
        assert view._style.svg(name, QColor("#000000")) is not None, f"icon file {name}.svg is missing"
    patterns = list(fc.EDGE_DASH.values())
    assert len(set(patterns)) == len(patterns), "two edge kinds share one dash pattern"
    legend = {e.text for e in view._entries()}
    assert {fc.status_text(s) for s in NODE_STATUSES} <= legend
    assert {fc.t(f"flowchart.edge.{k}") for k in EDGE_KINDS} <= legend
    assert {fc.kind_text(k) for k in NODE_KINDS} <= legend


@pytest.mark.parametrize("th", [theme.LIGHT, theme.DARK], ids=["light", "dark"])
def test_palette_contrast_meets_wcag_in_both_themes(rtl_app, th):
    pal = fc._make_palette(th)
    for name, st in pal.statuses.items():
        assert contrast(st.text, st.fill) >= 4.5, f"{name}: label text"
        assert contrast(pal.muted, st.fill) >= 4.5, f"{name}: footer text"
        assert contrast(st.icon, st.fill) >= 3.0, f"{name}: icon"
        assert contrast(st.border, pal.canvas) >= 3.0, f"{name}: outline against the canvas"
    assert contrast(pal.outline, pal.canvas) >= 3.0
    for kind, colour in pal.edges.items():
        assert contrast(colour, pal.canvas) >= 3.0, f"edge {kind}"
    assert contrast(pal.text, pal.canvas) >= 7.0
    assert contrast(pal.muted, pal.canvas) >= 4.5, "empty-state hint"
    assert contrast(pal.accent, pal.canvas) >= 3.0, "selection marker"


def test_elided_text_is_always_available_in_a_tooltip(make_view):
    long_label = "שלב עם שם ארוך מאוד מאוד שלא ייכנס בשתי שורות של הצומת בשום אופן וממשיך הלאה והלאה עוד קצת"
    long_sub = "הערה ארוכה מאוד מאוד מאוד מאוד מאוד מאוד מאוד"
    long_edge = "תווית ארוכה מאוד מאוד מאוד מאוד מאוד מאוד מאוד מאוד מאוד מאוד מאוד מאוד מאוד מאוד"
    graph = FlowGraph(
        (node("a", "התחלה", "start"), node("b", long_label, "stage", "active", long_sub), node("c", long_label + " 2", "decision", "blocked")),
        (FlowEdge("a", "b", "advance", long_edge), FlowEdge("b", "c")),
    )
    view = make_view(graph)
    items = {it.key: it for it in view.scene().items() if isinstance(it, fc._NodeItem)}
    for key, label, sub in (("b", long_label, long_sub), ("c", long_label + " 2", "")):
        content = view._measured.contents[key]
        assert "…" in "".join(content.lines) + content.footer, "precondition: something was elided"
        tip = items[key].toolTip()
        assert label in tip and (not sub or sub in tip)
    elided = [i for i, s in view._measured.label_texts.items() if "…" in s]
    assert elided == [0]
    tips = [it.toolTip() for it in view.scene().items() if isinstance(it, fc._LabelItem)]
    assert tips == [long_edge]


# ------------------------------------------------------------------------------------------------ visuals that must hold


def test_selected_node_is_distinguishable_without_colour(make_view):
    """The selection marker must change the grey-scale rendering (stroke width), not only the hue."""
    for status in (None, *NODE_STATUSES):
        view = make_view(FlowGraph((node("a", "שלב לבדיקה", "stage", status),)), 600, 400)
        view.set_legend_visible(False)

        def grey(image: QImage) -> list[float]:
            """Luminance of every pixel (0..255), i.e. what remains when the hue is ignored."""
            colours = (image.pixelColor(x, y) for y in range(image.height()) for x in range(image.width()))
            return [0.299 * c.red() + 0.587 * c.green() + 0.114 * c.blue() for c in colours]

        plain = grey(view.grab().toImage())
        view.select_node("a")
        marked = grey(view.grab().toImage())
        changed = sum(1 for p, m in zip(plain, marked, strict=True) if abs(p - m) > 40)
        assert changed > 150, f"selection barely changes the picture for status {status}: {changed}px"


def test_keyboard_focus_is_visible_on_the_view(rtl_app, qtbot):
    other = QLineEdit()
    view = FlowchartView()
    view.set_graph(experiment_graph())
    host = shown_host(qtbot, other, view, width=900, height=600)
    focus(other)
    assert host.isVisible()
    unfocused = view.grab().toImage()
    focus(view)
    focused = view.grab().toImage()
    y = view.height() // 2
    assert unfocused.pixelColor(0, y) != focused.pixelColor(0, y) or unfocused.pixelColor(1, y) != focused.pixelColor(1, y)


@pytest.mark.parametrize("scenario", ["light", "dark"])
@pytest.mark.parametrize("graph", [experiment_graph, lifecycle_graph, decision_fan_graph, big_graph], ids=lambda g: g.__name__)
@pytest.mark.parametrize("legend", [True, False], ids=["legend", "no_legend"])
def test_png_export_is_not_clipped_and_uses_the_theme_canvas(make_view, tmp_path, scenario, graph, legend, request):
    if scenario == "dark":
        request.getfixturevalue("dark_theme")
    view = make_view(graph())
    view.set_legend_visible(legend)
    out = tmp_path / "d.png"
    view.export_png(out)
    image = QImage(str(out))
    assert not image.isNull()
    assert border_ink(image) == {}, "ink touches the image border: something is clipped"
    canvas = QColor(theme.DARK.bg if scenario == "dark" else theme.LIGHT.bg)
    assert image.pixelColor(0, 0).name() == canvas.name()
    assert not list(tmp_path.glob("*.partial-*"))


def test_live_theme_switch_restyles_the_view_without_a_new_graph(rtl_app, make_view):
    view = make_view(lifecycle_graph({"start": "completed", "gate": "blocked"}))

    def probe():
        image = view.grab().toImage()
        return image.pixelColor(view.width() // 2, 70).name(), image.pixelColor(100, 20).name()

    assert probe() == (theme.LIGHT.bg.lower(), theme.LIGHT.surface.lower())
    theme.apply_theme(rtl_app, "dark")
    icons.clear_cache()
    try:
        rtl_app.processEvents()
        assert probe() == (theme.DARK.bg.lower(), theme.DARK.surface.lower())
        assert view.layout_result().nodes, "the graph survives the theme switch"
    finally:
        theme.apply_theme(rtl_app, "light")
        icons.clear_cache()
        rtl_app.processEvents()
    assert probe() == (theme.LIGHT.bg.lower(), theme.LIGHT.surface.lower())


@pytest.mark.parametrize("graph", [FlowGraph, experiment_graph], ids=["empty", "experiment"])
def test_widget_is_usable_at_its_minimum_size(make_view, graph):
    probe = FlowchartView()
    width, height = probe.minimumSizeHint().width(), probe.minimumSizeHint().height()
    probe.deleteLater()
    view = make_view(graph(), width, height)
    toolbar = view._toolbar
    assert toolbar.minimumSizeHint().width() <= view.width()
    box = toolbar.rect()
    for button in (toolbar.zoom_in, toolbar.zoom_out, toolbar.fit, toolbar.legend, toolbar.zoom_label):
        assert box.contains(button.geometry()), f"{button.accessibleName() or 'zoom label'} leaves the toolbar"
    if not view.graph().nodes:
        assert view.viewport().rect().contains(view._empty.geometry())
    assert uicheck.clipped_widgets(view) == []
