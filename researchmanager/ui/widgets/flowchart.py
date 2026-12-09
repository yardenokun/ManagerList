"""FlowchartView: data-driven process diagram drawn with QPainter on a QGraphicsScene (no charting library).

Renders a ``flow_model.FlowGraph``. Used by the workflow designer preview and by the lifecycle / run-status
screens. The geometry (layers, rows, routing of forward connectors, loops and skip arcs) comes from the Qt-free
``flowchart_layout`` module; this module measures Hebrew text, paints, handles input and exports.

Reading direction is right to left: the first node is at the right. Node kinds: stage (rounded rectangle),
optional (dashed outline plus the word "אופציונלי"), start / end (pill, the end one with a double border) and
decision (diamond). Edge kinds have distinct line styles and a toggleable legend (never colour alone); node
statuses show an icon and a Hebrew text besides the fill colour.

Input: click or Enter on a node emits ``node_clicked``; the arrow keys move the selection along edges (Left follows
the flow, Right goes back, Up/Down switch between branches), Home/End jump to the first/last node, Ctrl+wheel and
Ctrl+plus/minus/0 zoom, the plain wheel scrolls (horizontally when nothing scrolls vertically), dragging pans.

``export_png`` never opens a dialog: callers pick the path through ``ui.dialogs.pick_save_file``.
"""

from __future__ import annotations

import contextlib
import html
import math
import os
import textwrap
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from PySide6.QtCore import (
    QByteArray,
    QEvent,
    QMarginsF,
    QObject,
    QPoint,
    QPointF,
    QRectF,
    QSize,
    QSizeF,
    Qt,
    Signal,
)
from PySide6.QtGui import (
    QAccessible,
    QAccessibleEvent,
    QColor,
    QFont,
    QFontMetricsF,
    QImage,
    QImageReader,
    QKeyEvent,
    QMouseEvent,
    QPageLayout,
    QPageSize,
    QPainter,
    QPainterPath,
    QPainterPathStroker,
    QPdfWriter,
    QPen,
    QPolygonF,
    QResizeEvent,
    QShowEvent,
    QTransform,
    QWheelEvent,
)
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QApplication,
    QGraphicsItem,
    QGraphicsScene,
    QGraphicsSceneHelpEvent,
    QGraphicsView,
    QHBoxLayout,
    QLabel,
    QStyleOptionGraphicsItem,
    QToolButton,
    QToolTip,
    QWidget,
)

from researchmanager import app_paths
from researchmanager.errors import RMError, ValidationError
from researchmanager.i18n import t
from researchmanager.ui import icons, theme
from researchmanager.ui.widgets.flow_model import EDGE_KINDS, NODE_KINDS, NODE_STATUSES, FlowGraph, FlowNode
from researchmanager.ui.widgets.flowchart_layout import Layout, Metrics, PlacedEdge, PlacedNode, compute_layout

ZOOM_MIN = 0.05
ZOOM_MAX = 4.0
ZOOM_STEP = 1.2
FIT_READABLE = 0.55  # automatic mode fits the whole diagram only when that keeps text at least this large
EXPORT_SCALE = 2.0
EXPORT_MAX_PIXELS = 48_000_000
EXPORT_MAX_SIDE = 30_000
TOOLBAR_HEIGHT = 40
TIP_WIDTH = 80  # tooltip lines are wrapped at this many characters (a tooltip never wraps by itself)
DASH_CHUNK = 320.0  # a dashed connector is painted in runs of at most this many pixels (see _EdgeItem)
EXPORT_BAND = 2048  # device pixels per band when the PNG is rendered (progress / cancel granularity)
PDF_MAX_POINTS = 14400.0  # PDF viewers limit a page to 200 inches
PX_TO_POINT = 0.75  # one scene pixel is one CSS pixel = 0.75 pt

PAD_X = 12
PAD_Y = 8
FOOT_GAP = 3
ICON_SIZE = 13
ICON_GAP = 4
W_MIN = 128
W_MAX = 196
MIN_H = 44
DIAMOND_TEXT = 0.52  # share of a diamond's width the label may use
EDGE_LABEL_MAX = 190
ARROW_LEN = 10.0
ARROW_HALF = 5.0
CORNER = 8.0
CORNER_RADIUS = 10.0  # corner radius of a stage box
SAMPLE_RADIUS = 3.0  # the same corner on the 14 px high legend sample
LEGEND_GAP = 20
LEGEND_SAMPLE = 44

STATUS_ICONS = {
    "pending": "circle-dashed",
    "active": "player-play",
    "completed": "circle-check",
    "skipped": "player-skip-forward",
    "returned": "arrow-back-up",
    "blocked": "ban",
}
# Dash patterns in pixels (0 = solid). Each edge kind has its own pattern so kinds differ without colour.
EDGE_DASH: dict[str, tuple[float, ...]] = {
    "advance": (),
    "skip": (7.0, 4.0),
    "branch": (9.0, 3.0, 1.5, 3.0),
    "rework": (3.0, 3.0),
    "reopen": (0.1, 5.5),
}
EDGE_WIDTH = {"advance": 1.8, "skip": 1.8, "branch": 1.8, "rework": 2.1, "reopen": 2.4}


# ----------------------------------------------------------------------------------------------- colours and fonts


def _mix(fg: str | QColor, bg: str | QColor, alpha: float) -> QColor:
    a, b = QColor(fg), QColor(bg)
    channels = (a.red() * alpha + b.red() * (1 - alpha), a.green() * alpha + b.green() * (1 - alpha), a.blue() * alpha + b.blue() * (1 - alpha))
    return QColor(*(round(c) for c in channels))


@dataclass(frozen=True)
class _Status:
    fill: QColor
    border: QColor
    icon: QColor
    text: QColor


@dataclass(frozen=True)
class _Palette:
    canvas: QColor
    node_fill: QColor
    outline: QColor
    text: QColor
    muted: QColor
    accent: QColor
    label_border: QColor
    legend_fill: QColor
    legend_border: QColor
    edges: dict[str, QColor]
    statuses: dict[str, _Status]


def _make_palette(th: theme.Theme) -> _Palette:
    outline = _mix(th.text, th.surface, 0.55)
    text, muted = QColor(th.text), QColor(th.muted)

    def tint(color: str, amount: float) -> QColor:
        return _mix(color, th.surface, amount)

    statuses = {
        "pending": _Status(QColor(th.surface), outline, muted, text),
        "active": _Status(QColor(th.accent_soft), QColor(th.accent), QColor(th.accent), text),
        "completed": _Status(tint(th.success, 0.16), QColor(th.success), QColor(th.success), text),
        "skipped": _Status(QColor(th.surface_alt), muted, muted, muted),
        "returned": _Status(tint(th.warning, 0.18), QColor(th.warning), QColor(th.warning), text),
        "blocked": _Status(tint(th.danger, 0.16), QColor(th.danger), QColor(th.danger), text),
    }
    edges = {
        "advance": _mix(th.text, th.bg, 0.72),
        "skip": QColor(th.info),
        "branch": QColor(th.accent),
        "rework": QColor(th.warning),
        "reopen": QColor(th.danger),
    }
    return _Palette(
        canvas=QColor(th.bg), node_fill=QColor(th.surface), outline=outline, text=text, muted=muted,
        accent=QColor(th.accent), label_border=_mix(th.text, th.bg, 0.35), legend_fill=QColor(th.surface),
        legend_border=QColor(th.border), edges=edges, statuses=statuses,
    )


def _font(base: QFont, pixels: int, bold: bool = False) -> QFont:
    font = QFont(base)
    font.setPixelSize(pixels)
    font.setBold(bold)
    return font


class _Style:
    """Palette, fonts and font metrics for one theme (rebuilt by ``refresh_theme``)."""

    def __init__(self, th: theme.Theme, base: QFont) -> None:
        self.th = th
        self.pal = _make_palette(th)
        self.label_font = _font(base, 13)
        self.foot_font = _font(base, 11)
        self.edge_font = _font(base, 12)
        self.title_font = _font(base, 12, bold=True)
        self.fm_label = QFontMetricsF(self.label_font)
        self.fm_foot = QFontMetricsF(self.foot_font)
        self.fm_edge = QFontMetricsF(self.edge_font)
        self.fm_title = QFontMetricsF(self.title_font)
        self.lh = math.ceil(self.fm_label.height())
        self.fh = math.ceil(self.fm_foot.height())
        self.eh = math.ceil(self.fm_edge.height())
        self._svg: dict[tuple[str, str], QSvgRenderer] = {}

    def svg(self, name: str, color: QColor) -> QSvgRenderer | None:
        """Vector icon renderer (crisp at any zoom and in the 2x export); None when the icon file is missing."""
        key = (name, color.name())
        if key not in self._svg:
            path = app_paths.icons_dir() / f"{name}.svg"
            if not path.is_file():
                return None
            text = path.read_text(encoding="utf-8").replace("currentColor", color.name())
            self._svg[key] = QSvgRenderer(QByteArray(text.encode("utf-8")))
        return self._svg[key]

    def edge_pen(self, kind: str) -> QPen:
        width = EDGE_WIDTH[kind]
        pen = QPen(self.pal.edges[kind], width)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        dash = EDGE_DASH[kind]
        if dash:
            pen.setDashPattern([d / width for d in dash])
        if kind == "reopen":
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        return pen


def _paint_icon(painter: QPainter, name: str, rect: QRectF, color: QColor, style: _Style) -> None:
    renderer = style.svg(name, color)
    if renderer is None:
        return
    painter.save()
    if name in icons.DIRECTIONAL and QApplication.layoutDirection() == Qt.LayoutDirection.RightToLeft:
        painter.translate(rect.center())
        painter.scale(-1, 1)
        painter.translate(-rect.center())
    renderer.render(painter, rect)
    painter.restore()


# ----------------------------------------------------------------------------------------------- text helpers


def elide(text: str, fm: QFontMetricsF, width: float) -> str:
    """Shorten *text* at its logical end with an ellipsis so it fits *width* (independent of text direction)."""
    if fm.horizontalAdvance(text) <= width:
        return text
    ellipsis = "…"
    low, high = 0, len(text)
    while low < high:
        mid = (low + high + 1) // 2
        if fm.horizontalAdvance(text[:mid].rstrip() + ellipsis) <= width:
            low = mid
        else:
            high = mid - 1
    return text[:low].rstrip() + ellipsis if low else ellipsis


def wrap_label(text: str, fm: QFontMetricsF, width: float, max_lines: int = 2) -> list[str]:
    """Greedy word wrap into at most *max_lines* lines; whatever does not fit is elided on the last line."""
    words = text.split()
    if not words:
        return [""]
    lines: list[str] = []
    current = ""
    for word in words:
        candidate = f"{current} {word}" if current else word
        if current and fm.horizontalAdvance(candidate) > width:
            lines.append(current)
            current = word
        else:
            current = candidate
    lines.append(current)
    if len(lines) > max_lines:
        lines = [*lines[: max_lines - 1], " ".join(lines[max_lines - 1 :])]
    return [elide(line, fm, width) for line in lines]


def one_line(text: str) -> str:
    """Collapse every run of whitespace (line breaks included) to one space: painted labels are single lines."""
    return " ".join(text.split())


def safe_tip(text: str) -> str:
    """Tooltip markup that shows *text* literally.

    Qt treats a tooltip that starts with a known tag as rich text, so a stage or edge label such as ``<img src=...>``
    (user or imported-file text) would load a picture from disk or from a network share. Escaping everything and
    wrapping it in our own markup makes the tooltip rich text on purpose, with nothing in it that can be interpreted.
    The items keep the plain text in ``toolTip()``; ``_FlowScene.helpEvent`` converts it when it is shown.
    """
    if not text:
        return ""
    lines = [wrapped or "" for part in text.split("\n") for wrapped in (textwrap.wrap(part, TIP_WIDTH, break_long_words=False) or [""])]
    return "<p style='white-space:pre; margin:0'>" + "<br>".join(html.escape(line, quote=False) for line in lines) + "</p>"


def kind_text(kind: str) -> str:
    return t(f"flowchart.node.{kind}")


def status_text(status: str | None) -> str:
    return t(f"flowchart.status.{status}") if status else ""


def sub_text(node: FlowNode) -> str:
    return one_line(node.sublabel) or (t("flowchart.optional") if node.kind == "optional" else "")


def footer_text(node: FlowNode) -> str:
    return " · ".join(p for p in (status_text(node.status), sub_text(node)) if p)


def node_tooltip(node: FlowNode) -> str:
    parts = [one_line(node.label), sub_text(node), status_text(node.status), node.tooltip]
    out: list[str] = []
    for part in parts:
        if part and part not in out:
            out.append(part)
    return "\n".join(out)


# ----------------------------------------------------------------------------------------------- measuring


@dataclass(frozen=True)
class _NodeContent:
    lines: tuple[str, ...]
    footer: str
    icon: str | None
    tooltip: str


@dataclass(frozen=True)
class _Measured:
    metrics: Metrics
    contents: dict[str, _NodeContent]
    label_sizes: dict[int, tuple[float, float]]
    label_texts: dict[int, str]


def _text_avail(kind: str, width: float) -> float:
    if kind == "decision":
        return width * DIAMOND_TEXT
    if kind in ("start", "end"):
        return width - 2 * (PAD_X + 8)
    return width - 2 * PAD_X


def _footer_avail(kind: str, width: float, height: float, block: float) -> float:
    if kind == "decision":
        return max(0.0, width * (1 - block / height) * 0.92)
    return _text_avail(kind, width)


def _footer_width(node: FlowNode, st: _Style) -> float:
    text = footer_text(node)
    if not text:
        return 0.0
    return st.fm_foot.horizontalAdvance(text) + (ICON_SIZE + ICON_GAP if node.status else 0)


def _node_width(graph: FlowGraph, st: _Style) -> float:
    need = [float(W_MIN)]
    for n in graph.nodes:
        w1 = st.fm_label.horizontalAdvance(one_line(n.label))
        if n.kind == "decision":
            need.append(w1 / DIAMOND_TEXT)
        else:
            extra = 2 * (PAD_X + (8 if n.kind in ("start", "end") else 0))
            need.append(max(w1, _footer_width(n, st)) + extra)
    return float(min(W_MAX, 4 * math.ceil(max(need) / 4)))


def _build_contents(graph: FlowGraph, st: _Style, width: float) -> dict[str, list[str]]:
    return {n.key: wrap_label(n.label, st.fm_label, _text_avail(n.kind, width)) for n in graph.nodes}


def _node_height(graph: FlowGraph, st: _Style, lines: dict[str, list[str]]) -> float:
    rect_h = float(MIN_H)
    diamond_h = 0.0
    rect_nodes = [n for n in graph.nodes if n.kind != "decision"]
    if rect_nodes:
        body = max(len(lines[n.key]) for n in rect_nodes)
        foot = FOOT_GAP + st.fh if any(footer_text(n) for n in rect_nodes) else 0
        rect_h = max(rect_h, 2 * PAD_Y + body * st.lh + foot)
    for n in graph.nodes:
        if n.kind == "decision":
            block = len(lines[n.key]) * st.lh + (FOOT_GAP + st.fh if footer_text(n) else 0)
            diamond_h = max(diamond_h, block / (1 - DIAMOND_TEXT))
    return float(2 * math.ceil(max(rect_h, diamond_h) / 2))


def measure(graph: FlowGraph, st: _Style) -> _Measured:
    """Uniform node size from the longest Hebrew label, wrapped to two lines, plus edge-label sizes."""
    width = _node_width(graph, st)
    raw = _build_contents(graph, st, width)
    height = _node_height(graph, st, raw)
    contents: dict[str, _NodeContent] = {}
    for n in graph.nodes:
        block = len(raw[n.key]) * st.lh + (FOOT_GAP + st.fh if footer_text(n) else 0)
        avail = _footer_avail(n.kind, width, height, block) - (ICON_SIZE + ICON_GAP if n.status else 0)
        footer = elide(footer_text(n), st.fm_foot, avail) if footer_text(n) else ""
        icon = STATUS_ICONS[n.status] if n.status else None
        contents[n.key] = _NodeContent(tuple(raw[n.key]), footer, icon, node_tooltip(n))
    sizes: dict[int, tuple[float, float]] = {}
    texts: dict[int, str] = {}
    for i, e in enumerate(graph.edges):
        if e.label:
            text = elide(one_line(e.label), st.fm_edge, EDGE_LABEL_MAX)
            texts[i] = text
            sizes[i] = (math.ceil(st.fm_edge.horizontalAdvance(text)) + 16.0, float(st.eh + 4))
    return _Measured(Metrics(node_w=width, node_h=height), contents, sizes, texts)


# ----------------------------------------------------------------------------------------------- shapes


def node_path(kind: str, w: float, h: float, inset: float = 1.0, radius: float = CORNER_RADIUS) -> QPainterPath:
    """Outline of a node of *kind* inside a w x h box (``inset`` keeps the stroke inside the box).

    *radius* is the corner radius of a stage; start / end are full pills. A small legend sample passes a smaller
    radius so that a stage still reads as a rounded rectangle and not as an oval.
    """
    rect = QRectF(inset, inset, w - 2 * inset, h - 2 * inset)
    path = QPainterPath()
    if kind == "decision":
        path.addPolygon(QPolygonF([QPointF(w / 2, inset), QPointF(w - inset, h / 2), QPointF(w / 2, h - inset), QPointF(inset, h / 2)]))
        path.closeSubpath()
    elif kind in ("start", "end"):
        path.addRoundedRect(rect, rect.height() / 2, rect.height() / 2)
    else:
        path.addRoundedRect(rect, radius, radius)
    return path


def rounded_polyline(points: Sequence[tuple[float, float]], radius: float = CORNER) -> QPainterPath:
    """Orthogonal polyline with rounded corners (radius shrinks on short segments)."""
    pts = [QPointF(x, y) for x, y in points]
    path = QPainterPath(pts[0])
    for i in range(1, len(pts) - 1):
        p0, p1, p2 = pts[i - 1], pts[i], pts[i + 1]
        len_in, len_out = math.dist((p0.x(), p0.y()), (p1.x(), p1.y())), math.dist((p1.x(), p1.y()), (p2.x(), p2.y()))
        r = min(radius, len_in / 2, len_out / 2)
        if r < 0.5:
            path.lineTo(p1)
            continue
        a = QPointF(p1.x() - (p1.x() - p0.x()) / len_in * r, p1.y() - (p1.y() - p0.y()) / len_in * r)
        b = QPointF(p1.x() + (p2.x() - p1.x()) / len_out * r, p1.y() + (p2.y() - p1.y()) / len_out * r)
        path.lineTo(a)
        path.quadTo(p1, b)
    path.lineTo(pts[-1])
    return path


def polyline_pieces(
    points: Sequence[tuple[float, float]], radius: float = CORNER, chunk: float = DASH_CHUNK
) -> list[tuple[QPainterPath, float]]:
    """The path of ``rounded_polyline`` cut into pieces: (piece, arc length from the start to the piece's start).

    Straight runs longer than *chunk* are split. Painting a long dashed run as one path is super-linear in Qt's
    rasteriser (thousands of dashes in one fill): a 25 000 px dotted loop took almost a second, 100 000 px about
    a minute. Short pieces keep every fill small and let a painter skip the pieces outside its clip.
    """
    pts = [QPointF(x, y) for x, y in points]
    pieces: list[tuple[QPainterPath, float]] = []
    done = 0.0
    cursor = pts[0]

    def straight(a: QPointF, b: QPointF) -> None:
        nonlocal done, cursor
        total = math.dist((a.x(), a.y()), (b.x(), b.y()))
        if total < 1e-6:
            cursor = b
            return
        steps = max(1, math.ceil(total / chunk))
        for k in range(steps):
            u0, u1 = k / steps, (k + 1) / steps
            start = QPointF(a.x() + (b.x() - a.x()) * u0, a.y() + (b.y() - a.y()) * u0)
            end = QPointF(a.x() + (b.x() - a.x()) * u1, a.y() + (b.y() - a.y()) * u1)
            piece = QPainterPath(start)
            piece.lineTo(end)
            pieces.append((piece, done))
            done += total / steps
        cursor = b

    for i in range(1, len(pts) - 1):
        p0, p1, p2 = pts[i - 1], pts[i], pts[i + 1]
        len_in, len_out = math.dist((p0.x(), p0.y()), (p1.x(), p1.y())), math.dist((p1.x(), p1.y()), (p2.x(), p2.y()))
        r = min(radius, len_in / 2, len_out / 2)
        if r < 0.5:
            straight(cursor, p1)
            continue
        a = QPointF(p1.x() - (p1.x() - p0.x()) / len_in * r, p1.y() - (p1.y() - p0.y()) / len_in * r)
        b = QPointF(p1.x() + (p2.x() - p1.x()) / len_out * r, p1.y() + (p2.y() - p1.y()) / len_out * r)
        straight(cursor, a)
        curve = QPainterPath(a)
        curve.quadTo(p1, b)
        pieces.append((curve, done))
        done += curve.length()
        cursor = b
    straight(cursor, pts[-1])
    return pieces


def arrow_head(points: Sequence[tuple[float, float]]) -> tuple[QPolygonF, QPointF]:
    """(triangle, shortened end point): the tip sits exactly on the last point, pointing along the last segment."""
    (x0, y0), (x1, y1) = points[-2], points[-1]
    length = math.hypot(x1 - x0, y1 - y0) or 1.0
    ux, uy = (x1 - x0) / length, (y1 - y0) / length
    base = QPointF(x1 - ux * ARROW_LEN, y1 - uy * ARROW_LEN)
    left = QPointF(base.x() - uy * ARROW_HALF, base.y() + ux * ARROW_HALF)
    right = QPointF(base.x() + uy * ARROW_HALF, base.y() - ux * ARROW_HALF)
    end = QPointF(x1 - ux * ARROW_LEN * 0.6, y1 - uy * ARROW_LEN * 0.6)
    return QPolygonF([QPointF(x1, y1), left, right]), end


def _shift_into(lo: float, hi: float, seen_lo: float, seen_hi: float) -> float:
    """Smallest shift of the window [seen_lo, seen_hi] that covers [lo, hi] (the start wins when it cannot)."""
    if lo < seen_lo:
        return lo - seen_lo
    if hi > seen_hi:
        return min(hi - seen_hi, lo - seen_lo)
    return 0.0


# ----------------------------------------------------------------------------------------------- scene items


class _NodeItem(QGraphicsItem):
    """One diagram box. Painting reads the current ``_Style`` so a theme change only needs ``update()``."""

    def __init__(self, placed: PlacedNode, node: FlowNode, content: _NodeContent, st: _Style) -> None:
        super().__init__()
        self.key = placed.key
        self.kind = placed.kind
        self.status = node.status
        self._w, self._h = placed.w, placed.h
        self._content = content
        self._st = st
        self._marked = False
        self.setPos(placed.x, placed.y)
        self.setZValue(2)
        self.setToolTip(content.tooltip)
        self._shape = node_path(self.kind, self._w, self._h)
        self._inner = node_path(self.kind, self._w, self._h, inset=4.5) if self.kind == "end" else None

    def set_marked(self, marked: bool) -> None:
        if marked != self._marked:
            self._marked = marked
            self.update()

    def marked(self) -> bool:
        return self._marked

    def boundingRect(self) -> QRectF:  # noqa: N802 (Qt override)
        return QRectF(-3, -3, self._w + 6, self._h + 6)

    def shape(self) -> QPainterPath:
        return self._shape

    def paint(self, painter: QPainter, option: QStyleOptionGraphicsItem, widget: QWidget | None = None) -> None:
        pal = self._st.pal
        look = pal.statuses[self.status or "pending"]
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        fill = look.fill if self.status else pal.node_fill
        border = look.border if self.status else pal.outline
        pen = QPen(border, 2.0 if self.status in ("active", "returned", "blocked", "completed") else 1.6)
        if self.kind == "optional":
            pen.setDashPattern([5.0 / pen.widthF(), 3.5 / pen.widthF()])
        if self._marked:
            pen = QPen(pal.accent, 3.4)
        painter.setBrush(fill)
        painter.setPen(pen)
        painter.drawPath(self._shape)
        if self._inner is not None:
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(border, 1.4))
            painter.drawPath(self._inner)
        self._paint_text(painter, look)

    def _paint_text(self, painter: QPainter, look: _Status) -> None:
        st, c = self._st, self._content
        avail = _text_avail(self.kind, self._w)
        block = len(c.lines) * st.lh + (FOOT_GAP + st.fh if c.footer else 0)
        y = (self._h - block) / 2
        painter.setFont(st.label_font)
        painter.setPen(look.text if self.status == "skipped" else st.pal.text)
        for line in c.lines:
            painter.drawText(QRectF((self._w - avail) / 2, y, avail, st.lh), Qt.AlignmentFlag.AlignCenter, line)
            y += st.lh
        if c.footer:
            self._paint_footer(painter, y + FOOT_GAP, look)

    def _paint_footer(self, painter: QPainter, y: float, look: _Status) -> None:
        st, c = self._st, self._content
        painter.setFont(st.foot_font)
        painter.setPen(st.pal.muted if self.status != "skipped" else look.text)
        tw = st.fm_foot.horizontalAdvance(c.footer)
        total = tw + (ICON_SIZE + ICON_GAP if c.icon else 0)
        x = (self._w - total) / 2
        painter.drawText(QRectF(x, y, tw, st.fh), Qt.AlignmentFlag.AlignCenter, c.footer)
        if c.icon:
            icon_rect = QRectF(x + tw + ICON_GAP, y + (st.fh - ICON_SIZE) / 2, ICON_SIZE, ICON_SIZE)
            _paint_icon(painter, c.icon, icon_rect, look.icon, st)


class _EdgeItem(QGraphicsItem):
    """A routed connector with its arrowhead; the line style depends on the edge kind."""

    def __init__(self, edge: PlacedEdge, st: _Style, tooltip: str) -> None:
        super().__init__()
        self.index = edge.index
        self.kind = edge.kind
        self._st = st
        self.setZValue(1)
        self.setToolTip(tooltip)
        head, end = arrow_head(edge.points)
        self._head = head
        pts = [*edge.points[:-1], (end.x(), end.y())]
        self._path = rounded_polyline(pts)
        # dashed kinds are painted piece by piece (see polyline_pieces); a solid line is one cheap path
        self._pieces = (
            [(path, path.boundingRect().adjusted(-4, -4, 4, 4), offset) for path, offset in polyline_pieces(pts)]
            if EDGE_DASH[self.kind]
            else []
        )
        stroker = QPainterPathStroker()
        stroker.setWidth(10)
        self._shape = stroker.createStroke(self._path)
        self._shape.addPolygon(head)
        self._bounds = self._shape.boundingRect().adjusted(-4, -4, 4, 4)

    def boundingRect(self) -> QRectF:  # noqa: N802 (Qt override)
        return self._bounds

    def shape(self) -> QPainterPath:
        return self._shape

    def paint(self, painter: QPainter, option: QStyleOptionGraphicsItem, widget: QWidget | None = None) -> None:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        color = self._st.pal.edges[self.kind]
        painter.setBrush(Qt.BrushStyle.NoBrush)
        pen = self._st.edge_pen(self.kind)
        painter.setPen(pen)
        if self._pieces:
            self._paint_dashed(painter, pen)
        else:
            painter.drawPath(self._path)
        painter.setBrush(color)
        painter.setPen(QPen(color, 1.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        painter.drawPolygon(self._head)

    def _paint_dashed(self, painter: QPainter, pen: QPen) -> None:
        """Paint the pieces that touch the painter's clip, each with the dash phase it has on the whole path."""
        clip = painter.clipBoundingRect()
        clipped = clip.width() > 0 and clip.height() > 0  # a view paints without a usable clip rectangle: draw all
        pattern = sum(pen.dashPattern())
        for path, box, offset in self._pieces:
            if clipped and not clip.intersects(box):
                continue
            piece_pen = QPen(pen)
            piece_pen.setDashOffset((offset / pen.widthF()) % pattern)
            painter.setPen(piece_pen)
            painter.drawPath(path)


class _LabelItem(QGraphicsItem):
    """Edge label: a small pill with an opaque background so the connector passes behind it."""

    def __init__(self, rect: tuple[float, float, float, float], text: str, full: str, st: _Style) -> None:
        super().__init__()
        self._rect = QRectF(*rect)
        self._text = text
        self._st = st
        self.setZValue(3)
        self.setToolTip(full if full != text else "")

    def boundingRect(self) -> QRectF:  # noqa: N802 (Qt override)
        return self._rect.adjusted(-2, -2, 2, 2)

    def paint(self, painter: QPainter, option: QStyleOptionGraphicsItem, widget: QWidget | None = None) -> None:
        pal = self._st.pal
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setBrush(pal.canvas)
        painter.setPen(QPen(pal.label_border, 1.0))
        radius = self._rect.height() / 2
        painter.drawRoundedRect(self._rect, radius, radius)
        painter.setFont(self._st.edge_font)
        painter.setPen(pal.text)
        painter.drawText(self._rect, Qt.AlignmentFlag.AlignCenter, self._text)


@dataclass(frozen=True)
class _Entry:
    group: str  # edge | node | status
    key: str
    text: str
    sample: float  # width of the sample drawn before the text


class _LegendItem(QGraphicsItem):
    """The legend: one sample plus Hebrew name per edge kind, node kind and status that occurs in the graph."""

    ROW_H = 26
    PAD = 10
    GAP = 22

    def __init__(self, entries: Sequence[_Entry], st: _Style, max_width: float) -> None:
        super().__init__()
        self._entries = list(entries)
        self._st = st
        self.setZValue(0)
        self._slots: list[tuple[_Entry, float, float]] = []  # entry, x of the sample's right edge, y of the row top
        self._title_w = st.fm_title.horizontalAdvance(t("flowchart.legend_title"))
        self._size = self._arrange(max_width)

    def _arrange(self, max_width: float) -> QSizeF:
        st = self._st
        y = self.PAD
        right_limit = max(max_width, 200.0) - self.PAD
        x = row_start = self.PAD + self._title_w + self.GAP  # offsets are measured from the right edge
        widest = x
        for entry in self._entries:
            w = entry.sample + 6 + st.fm_label.horizontalAdvance(entry.text)
            if x > row_start and x + w > right_limit:
                x = row_start = self.PAD
                y += self.ROW_H
            self._slots.append((entry, x, y))
            x += w + self.GAP
            widest = max(widest, x - self.GAP)
        return QSizeF(widest + self.PAD, y + self.ROW_H + self.PAD)

    def size(self) -> QSizeF:
        return self._size

    def boundingRect(self) -> QRectF:  # noqa: N802 (Qt override)
        return QRectF(0, 0, self._size.width(), self._size.height())

    def paint(self, painter: QPainter, option: QStyleOptionGraphicsItem, widget: QWidget | None = None) -> None:
        pal, st = self._st.pal, self._st
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setBrush(pal.legend_fill)
        painter.setPen(QPen(pal.legend_border, 1.0))
        painter.drawRoundedRect(QRectF(0.5, 0.5, self._size.width() - 1, self._size.height() - 1), 8, 8)
        w = self._size.width()
        painter.setFont(st.title_font)
        painter.setPen(pal.text)
        painter.drawText(QRectF(w - self.PAD - self._title_w, self.PAD, self._title_w, self.ROW_H), Qt.AlignmentFlag.AlignCenter, t("flowchart.legend_title"))
        for entry, x, y in self._slots:
            self._paint_entry(painter, entry, w - x, y)

    def _paint_entry(self, painter: QPainter, entry: _Entry, right: float, y: float) -> None:
        """Paint one entry whose sample's right edge is at *right* (entries run right to left)."""
        st = self._st
        cy = y + self.ROW_H / 2
        sample = QRectF(right - entry.sample, cy - 8, entry.sample, 16)
        if entry.group == "edge":
            self._paint_edge_sample(painter, entry.key, sample)
        elif entry.group == "node":
            self._paint_node_sample(painter, entry.key, sample)
        else:
            look = st.pal.statuses[entry.key]
            _paint_icon(painter, STATUS_ICONS[entry.key], QRectF(sample.center().x() - 7, cy - 7, 14, 14), look.icon, st)
        text_w = st.fm_label.horizontalAdvance(entry.text)
        painter.setFont(st.label_font)
        painter.setPen(st.pal.text)
        painter.drawText(QRectF(sample.left() - 6 - text_w, y, text_w, self.ROW_H), Qt.AlignmentFlag.AlignCenter, entry.text)

    def _paint_edge_sample(self, painter: QPainter, kind: str, rect: QRectF) -> None:
        cy = rect.center().y()
        pts = [(rect.right(), cy), (rect.left(), cy)]
        head, end = arrow_head(pts)
        painter.setPen(self._st.edge_pen(kind))
        painter.drawLine(QPointF(rect.right(), cy), end)
        color = self._st.pal.edges[kind]
        painter.setBrush(color)
        painter.setPen(QPen(color, 1.0))
        painter.drawPolygon(head)

    def _paint_node_sample(self, painter: QPainter, kind: str, rect: QRectF) -> None:
        pal = self._st.pal
        w, h = (22.0, 16.0) if kind == "decision" else (rect.width(), 14.0)
        box = QRectF(rect.center().x() - w / 2, rect.center().y() - h / 2, w, h)
        painter.save()
        painter.translate(box.topLeft())
        pen = QPen(pal.outline, 1.5)
        if kind == "optional":
            pen.setDashPattern([3.0, 2.2])
        painter.setBrush(pal.node_fill)
        painter.setPen(pen)
        shape = node_path(kind, w, h, inset=1.0, radius=SAMPLE_RADIUS)
        painter.drawPath(shape)
        if kind == "end":
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(pal.outline, 1.0))
            painter.drawPath(node_path(kind, w, h, inset=3.5))
        painter.restore()


# ----------------------------------------------------------------------------------------------- toolbar


class _FlowToolbar(QWidget):
    """Zoom and legend buttons in a slim strip above the canvas (outside the viewport, so it never covers nodes)."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setObjectName("flow_toolbar")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 4, 8, 4)
        layout.setSpacing(4)
        self.zoom_in = self._button("plus", "flowchart.zoom_in")
        self.zoom_out = self._button("minus", "flowchart.zoom_out")
        self.fit = self._button("arrows-maximize", "flowchart.zoom_fit")
        self.zoom_label = QLabel()
        self.zoom_label.setObjectName("muted")
        self.zoom_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.zoom_label.setMinimumWidth(52)
        self.zoom_label.setToolTip(t("flowchart.zoom_level"))
        self.legend = self._button("info-circle", "flowchart.legend_toggle")
        self.legend.setCheckable(True)
        for widget in (self.zoom_in, self.zoom_out, self.zoom_label, self.fit):
            layout.addWidget(widget)
        layout.addStretch(1)
        layout.addWidget(self.legend)

    def _button(self, icon_name: str, key: str) -> QToolButton:
        button = QToolButton()
        button.setIconSize(QSize(18, 18))
        button.setToolTip(t(key))
        button.setAccessibleName(t(key))
        button.setMinimumSize(32, 32)
        button.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        button.setProperty("rm_icon", icon_name)
        return button

    def refresh_icons(self) -> None:
        for button in (self.zoom_in, self.zoom_out, self.fit, self.legend):
            button.setIcon(icons.icon(str(button.property("rm_icon")), size=18, color=theme.current().text))

    def set_zoom(self, zoom: float) -> None:
        self.zoom_label.setText(t("flowchart.zoom_label", percent=round(zoom * 100)))


# ----------------------------------------------------------------------------------------------- the view


class _FlowScene(QGraphicsScene):
    """Scene that shows the tooltip of an item as literal text (``safe_tip``), never as markup."""

    def helpEvent(self, event: QGraphicsSceneHelpEvent) -> None:  # noqa: N802 (Qt override)
        item = next((i for i in self.items(event.scenePos()) if i.toolTip()), None)
        QToolTip.showText(event.screenPos() if item else QPoint(), safe_tip(item.toolTip()) if item else "")
        event.setAccepted(item is not None)


@dataclass
class _Built:
    """What ``FlowchartView._populate`` put into a scene."""

    nodes: dict[str, _NodeItem]
    legend: _LegendItem | None
    rect: QRectF


def _bands(width: int, height: int) -> list[tuple[int, int, int, int]]:
    """Cut a width x height image into strips of at most EXPORT_BAND pixels along its longer side."""
    if width >= height:
        return [(x, 0, min(EXPORT_BAND, width - x), height) for x in range(0, width, EXPORT_BAND)]
    return [(0, y, width, min(EXPORT_BAND, height - y)) for y in range(0, height, EXPORT_BAND)]


def _plain_path(path: str | os.PathLike[str]) -> str:
    """The export destination as a string; a path with a NUL character is refused like any unwritable path."""
    text = os.fspath(path)
    if "\0" in text:
        raise RMError("flowchart_export_failed", detail="path contains a NUL character", path=text.replace("\0", "?"))
    return text


def _write_atomically(path: str, write: Callable[[str], None]) -> None:
    """Run ``write(tmp)`` for a temporary ``*.partial-<id>`` file next to *path* and rename it over *path*.

    On any failure the temporary file is removed, *path* is left untouched and ``RMError`` is raised.
    """
    tmp = f"{path}.partial-{uuid.uuid4().hex[:8]}"
    try:
        write(tmp)
        os.replace(tmp, path)
    except (OSError, ValueError) as exc:
        with contextlib.suppress(OSError, ValueError):
            os.remove(tmp)
        raise RMError("flowchart_export_failed", detail=str(exc), path=path) from exc


class FlowchartView(QGraphicsView):
    """Process diagram for a ``FlowGraph`` (see the module docstring for behaviour)."""

    node_clicked = Signal(str)
    selection_changed = Signal(object)  # str | None
    zoom_changed = Signal(float)

    _bar_box: QWidget | None = None  # QAbstractScrollArea filters events of its own children before __init__ ends

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._scene = _FlowScene(self)
        self.setScene(self._scene)
        self.setObjectName("flowchart")
        self.setRenderHints(
            QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing | QPainter.RenderHint.SmoothPixmapTransform
        )
        self.setFrameShape(QGraphicsView.Shape.StyledPanel)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorViewCenter)
        self.setResizeAnchor(QGraphicsView.ViewportAnchor.AnchorViewCenter)
        self.setViewportUpdateMode(QGraphicsView.ViewportUpdateMode.SmartViewportUpdate)
        self.setMouseTracking(True)
        self.setAccessibleName(t("flowchart.name"))
        self.setAccessibleDescription(t("flowchart.empty"))
        self._graph = FlowGraph()
        self._layout = Layout()
        self._measured: _Measured | None = None
        self._style = _Style(theme.current(), self.font())
        self._node_items: dict[str, _NodeItem] = {}
        self._order: list[str] = []  # node keys in reading order (column by column, right to left)
        self._legend_item: _LegendItem | None = None
        self._legend_visible = True
        self._selected: str | None = None
        self._zoom = 1.0
        self._mode = "auto"  # auto | fit | manual: who decides the zoom (the window, the Fit button, the reader)
        self._reading_moved = False  # auto mode only: the reader scrolled away from the start of the flow
        self._busy = 0  # > 0 while the view moves itself: scroll bar changes are then not the reader's
        self._press: QPoint | None = None
        self._press_key: str | None = None
        self._pan_origin: QPointF | None = None
        self._dragged = False
        self._fixing_bar = False
        self._toolbar = _FlowToolbar(self)
        self.setViewportMargins(0, TOOLBAR_HEIGHT, 0, 0)
        self._bar_box = self.verticalScrollBar().parentWidget()  # Qt's container of the vertical scroll bar
        self._bar_box.installEventFilter(self)
        self.horizontalScrollBar().valueChanged.connect(self._on_scrolled)
        self.verticalScrollBar().valueChanged.connect(self._on_scrolled)
        self._toolbar.zoom_in.clicked.connect(self.zoom_in)
        self._toolbar.zoom_out.clicked.connect(self.zoom_out)
        self._toolbar.fit.clicked.connect(self.fit_to_window)
        self._toolbar.legend.setChecked(True)
        self._toolbar.legend.toggled.connect(self.set_legend_visible)
        self._empty = QLabel(t("flowchart.empty"), self.viewport())
        self._empty.setObjectName("muted")
        self._empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty.setWordWrap(True)
        self._theme_name = theme.current().name
        self.refresh_theme()
        self._toolbar.set_zoom(self._zoom)
        self._update_chrome()

    # ------------------------------------------------------------------ public API
    def sizeHint(self) -> QSize:  # noqa: N802 (Qt override)
        return QSize(720, 420)

    def minimumSizeHint(self) -> QSize:  # noqa: N802 (Qt override)
        return QSize(280, TOOLBAR_HEIGHT + 120)

    def graph(self) -> FlowGraph:
        return self._graph

    def layout_result(self) -> Layout:
        """The computed geometry (scene coordinates) of the current graph."""
        return self._layout

    def set_graph(self, graph: FlowGraph) -> None:
        """Show *graph*.

        The selection survives when its node still exists, a manual zoom survives, and when *graph* is a refreshed
        version of the diagram on show (most nodes keep their keys) the reader keeps the position they scrolled to;
        another diagram starts at the beginning of the flow.
        """
        previous = self._selected
        old_keys = {n.key for n in self._graph.nodes}
        centre = self.mapToScene(self.viewport().rect().center()) if old_keys else None
        self._graph = graph
        new_keys = {n.key for n in graph.nodes}
        same_diagram = bool(old_keys) and 2 * len(old_keys & new_keys) >= max(len(old_keys), len(new_keys))
        if not same_diagram:
            self._reading_moved = False
        keep = previous if previous in new_keys else None
        self._selected = keep
        self._measured = measure(graph, self._style) if graph.nodes else None
        self._layout = (
            compute_layout(graph, self._measured.metrics, self._measured.label_sizes) if self._measured else Layout()
        )
        self._order = [n.key for n in sorted(self._layout.nodes.values(), key=lambda n: (n.layer, n.row, n.index))]
        with self._programmatic():
            self._rebuild_scene()
            self.setAccessibleDescription("\n".join(self.describe()) or t("flowchart.empty"))
            self._update_chrome()
            self._apply_mode(keep=centre if same_diagram else None)
        if previous is not None and keep is None:
            self.selection_changed.emit(None)
        self._announce_selection()

    def select_node(self, key: str | None) -> None:
        """Select the node *key* and scroll it into view (``None`` or an unknown key clears the selection).

        Never emits ``node_clicked``; ``selection_changed`` fires when the selection actually changes. The view
        scrolls the least amount that shows the node, so a screen that selects the active stage of a long process
        needs no extra call.
        """
        self._select(key if key in self._node_items else None, ensure_visible=True)

    def selected_key(self) -> str | None:
        return self._selected

    def zoom_factor(self) -> float:
        return self._zoom

    def zoom_in(self) -> None:
        self._zoom_by(ZOOM_STEP)

    def zoom_out(self) -> None:
        self._zoom_by(1 / ZOOM_STEP)

    def reset_zoom(self) -> None:
        """Back to 100 % (a no-op while there is nothing to show)."""
        if not self._graph.nodes:
            return
        self._mode = "manual"
        self._set_zoom(1.0)

    def fit_to_window(self) -> None:
        """Scale to the window, never above 100 %, so that the whole diagram is visible.

        The scale never goes below ``ZOOM_MIN`` (5 %): a diagram too large for that (a chain of about 500 stages)
        is shown as large as the limit allows and the rest is reached by scrolling.
        """
        if not self._graph.nodes:
            return
        self._mode = "fit"
        self._reading_moved = False
        with self._programmatic():
            self._fit()

    def legend_visible(self) -> bool:
        return self._legend_visible

    def set_legend_visible(self, visible: bool) -> None:
        visible = bool(visible)
        changed = visible != self._legend_visible
        self._legend_visible = visible
        self._sync_legend_button()
        if changed and self._measured is not None:
            with self._programmatic():
                self._rebuild_scene()
                self._apply_mode()

    def describe(self) -> list[str]:
        """Textual alternative of the diagram: one Hebrew line per node, then one per edge (also the accessible text)."""
        labels = {n.key: one_line(n.label) for n in self._graph.nodes}
        lines = [self._describe_node(n, labels[n.key]) for n in self._graph.nodes]
        for e in self._graph.edges:
            key = "flowchart.describe.edge_label" if e.label else "flowchart.describe.edge"
            lines.append(
                t(key, kind=t(f"flowchart.edge.{e.kind}"), label=one_line(e.label), src=labels[e.src], dst=labels[e.dst])
            )
        return lines

    def describe_selection(self) -> str:
        """The description line of the selected node ('' when nothing is selected)."""
        node = next((n for n in self._graph.nodes if n.key == self._selected), None)
        return self._describe_node(node, one_line(node.label)) if node else ""

    @staticmethod
    def _describe_node(node: FlowNode, label: str) -> str:
        if node.status:
            return t("flowchart.describe.node_status", kind=kind_text(node.kind), label=label, status=status_text(node.status))
        return t("flowchart.describe.node", kind=kind_text(node.kind), label=label)

    def node_rect(self, key: str) -> QRectF:
        """Scene rectangle of node *key* (raises KeyError for unknown keys)."""
        p = self._layout.nodes[key]
        return QRectF(p.x, p.y, p.w, p.h)

    def node_view_center(self, key: str) -> QPoint:
        """Position of the node's centre in viewport pixels (for scripted clicks in tests)."""
        return self.mapFromScene(self.node_rect(key).center())

    def refresh_theme(self) -> None:
        """Re-read ``theme.current()``: colours of nodes, edges, legend, toolbar and the view frame."""
        th = theme.current()
        self._theme_name = th.name
        self._style = _Style(th, self.font())
        self.setBackgroundBrush(self._style.pal.canvas)
        self.setStyleSheet(
            f"QGraphicsView#flowchart {{ background: {th.surface}; border: 1px solid {th.border}; }}"
            f"QGraphicsView#flowchart:focus {{ border: 2px solid {th.accent}; }}"
            f"QWidget#flow_toolbar {{ background: {th.surface}; border-bottom: 1px solid {th.border}; }}"
        )
        self._toolbar.refresh_icons()
        if self._graph.nodes:
            self._measured = measure(self._graph, self._style)
            self._layout = compute_layout(self._graph, self._measured.metrics, self._measured.label_sizes)
            with self._programmatic():
                self._rebuild_scene()
                self._apply_mode()
        self.viewport().update()

    # ------------------------------------------------------------------ export
    def export_png(self, path: str | os.PathLike[str], progress: Callable[[float], bool] | None = None) -> bool:
        """Write the whole diagram (and the legend if shown) as a PNG, rendered at 2x on the theme's canvas colour.

        The image is rendered from a private copy of the scene (the selection is never drawn and the live view is
        not touched), written to a temporary ``*.partial-<id>`` file next to *path*, verified, and renamed over
        *path*; on any failure the temporary file is removed and *path* is left untouched. Raises
        ``ValidationError`` (``flowchart_empty``) for an empty diagram and ``RMError`` (``flowchart_export_failed``)
        when writing fails. Very large diagrams are scaled down to stay under ``EXPORT_MAX_PIXELS`` /
        ``EXPORT_MAX_SIDE``.

        The scene belongs to the GUI thread, so the export runs there, but in bands: *progress* (optional) is called
        with the finished fraction before every band and once at 1.0, and returns False to cancel (then nothing is
        written and the result is False). The callback may keep the window alive (``processEvents``, a progress
        dialog with a cancel button); the render does not depend on the live view, so interaction in the
        meantime cannot corrupt it. Returns True when the file was written.
        """
        if not self._graph.nodes:
            raise ValidationError("flowchart_empty")
        target = _plain_path(path)
        image = self._render_image(progress)
        if image is None:
            return False

        def write(tmp: str) -> None:
            if image.isNull():
                raise OSError("image could not be allocated")
            if not image.save(tmp, "PNG"):
                raise OSError("QImage.save failed")
            if QImageReader(tmp).size() != image.size():
                raise OSError("written PNG failed verification")

        _write_atomically(target, write)
        return True

    def export_pdf(self, path: str | os.PathLike[str]) -> None:
        """Write the diagram as a one-page vector PDF (text stays text, fonts are embedded by Qt).

        The page is the size of the diagram (1 scene pixel = 0.75 pt, scaled down beyond the 200-inch page limit
        of PDF viewers) on the theme's canvas colour. Same atomic write and the same errors as ``export_png``.
        """
        if not self._graph.nodes:
            raise ValidationError("flowchart_empty")
        target = _plain_path(path)
        scene = _FlowScene()
        try:
            rect = self._populate(scene, marked=None, legend_on=self._legend_visible).rect
            _write_atomically(target, lambda tmp: self._write_pdf(tmp, scene, rect))
        finally:
            scene.clear()

    def _write_pdf(self, tmp: str, scene: QGraphicsScene, rect: QRectF) -> None:
        scale = min(PX_TO_POINT, PDF_MAX_POINTS / max(rect.width(), rect.height(), 1.0))
        writer = QPdfWriter(tmp)
        writer.setResolution(72)
        writer.setPageSize(QPageSize(QSizeF(rect.width() * scale, rect.height() * scale), QPageSize.Unit.Point))
        writer.setPageMargins(QMarginsF(0, 0, 0, 0), QPageLayout.Unit.Point)
        writer.setTitle(t("flowchart.name"))
        painter = QPainter(writer)
        if not painter.isActive():
            raise OSError("the PDF file could not be opened")
        target = QRectF(0, 0, writer.width(), writer.height())
        painter.fillRect(target, self._style.pal.canvas)
        painter.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing)
        scene.render(painter, target, rect, Qt.AspectRatioMode.IgnoreAspectRatio)
        painter.end()
        with open(tmp, "rb") as handle:
            head = handle.read(5)
            handle.seek(max(0, os.path.getsize(tmp) - 1024))
            tail = handle.read()
        if head != b"%PDF-" or b"%%EOF" not in tail:
            raise OSError("written PDF failed verification")

    def _render_image(self, progress: Callable[[float], bool] | None = None) -> QImage | None:
        """Render the private export scene band by band; None when *progress* asked to cancel."""
        scene = _FlowScene()
        try:
            rect = self._populate(scene, marked=None, legend_on=self._legend_visible).rect
            w, h = max(rect.width(), 1.0), max(rect.height(), 1.0)
            scale = min(EXPORT_SCALE, math.sqrt(EXPORT_MAX_PIXELS / (w * h)), EXPORT_MAX_SIDE / max(w, h))
            image = QImage(math.ceil(w * scale), math.ceil(h * scale), QImage.Format.Format_RGB32)
            if image.isNull():
                return image
            image.fill(self._style.pal.canvas)
            sx, sy = image.width() / w, image.height() / h
            bands = _bands(image.width(), image.height())
            painter = QPainter(image)
            painter.setRenderHints(
                QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing | QPainter.RenderHint.SmoothPixmapTransform
            )
            for i, (bx, by, bw, bh) in enumerate(bands):
                if progress is not None and not progress(i / len(bands)):
                    painter.end()
                    return None
                dest = QRectF(bx, by, bw, bh)
                source = QRectF(rect.x() + bx / sx, rect.y() + by / sy, bw / sx, bh / sy)
                painter.save()
                painter.setClipRect(dest)
                scene.render(painter, dest, source, Qt.AspectRatioMode.IgnoreAspectRatio)
                painter.restore()
            painter.end()
            if progress is not None and not progress(1.0):
                return None
            return image
        finally:
            scene.clear()

    # ------------------------------------------------------------------ scene
    def _entries(self) -> list[_Entry]:
        entries: list[_Entry] = []
        kinds_used = {e.kind for e in self._graph.edges}
        for kind in EDGE_KINDS:
            if kind in kinds_used:
                entries.append(_Entry("edge", kind, t(f"flowchart.edge.{kind}"), LEGEND_SAMPLE))
        node_kinds = {n.kind for n in self._graph.nodes}
        for kind in NODE_KINDS:
            if kind in node_kinds:
                entries.append(_Entry("node", kind, kind_text(kind), 30.0))
        statuses = {n.status for n in self._graph.nodes if n.status}
        for status in NODE_STATUSES:
            if status in statuses:
                entries.append(_Entry("status", status, status_text(status), 18.0))
        return entries

    def _rebuild_scene(self) -> None:
        self._scene.clear()
        self._node_items = {}
        self._legend_item = None
        if self._measured is None:
            self._scene.setSceneRect(QRectF())
            return
        built = self._populate(self._scene, marked=self._selected, legend_on=self._legend_visible)
        self._node_items, self._legend_item = built.nodes, built.legend
        self._scene.setSceneRect(built.rect)

    def _populate(self, scene: QGraphicsScene, *, marked: str | None, legend_on: bool) -> _Built:
        """Add the items of the current graph to *scene* (the live scene or a private one for exporting)."""
        assert self._measured is not None  # noqa: S101 (callers check for nodes)
        st, lay, mes = self._style, self._layout, self._measured
        labels = {n.key: one_line(n.label) for n in self._graph.nodes}
        for edge in lay.edges:
            scene.addItem(_EdgeItem(edge, st, self._edge_tooltip(edge, labels)))
            if edge.label_rect is not None:
                scene.addItem(_LabelItem(edge.label_rect, mes.label_texts[edge.index], one_line(edge.label), st))
        nodes = {n.key: n for n in self._graph.nodes}
        items: dict[str, _NodeItem] = {}
        for key, placed in lay.nodes.items():
            item = _NodeItem(placed, nodes[key], mes.contents[key], st)
            item.set_marked(key == marked)
            scene.addItem(item)
            items[key] = item
        rect, legend = self._place_legend(scene, QRectF(*lay.bounds), legend_on)
        return _Built(items, legend, rect)

    @staticmethod
    def _edge_tooltip(edge: PlacedEdge, labels: dict[str, str]) -> str:
        key = "flowchart.describe.edge_label" if edge.label else "flowchart.describe.edge"
        kind = t(f"flowchart.edge.{edge.kind}")
        return t(key, kind=kind, label=one_line(edge.label), src=labels[edge.src], dst=labels[edge.dst])

    def _place_legend(self, scene: QGraphicsScene, bounds: QRectF, legend_on: bool) -> tuple[QRectF, _LegendItem | None]:
        """Put the legend below the diagram, aligned to its start (right) edge; returns the scene rectangle."""
        if not legend_on:
            return bounds, None
        margin = 24.0
        legend = _LegendItem(self._entries(), self._style, max(bounds.width() - 2 * margin, 420.0))
        size = legend.size()
        legend.setPos(bounds.right() - margin - size.width(), bounds.bottom() - margin + LEGEND_GAP)
        scene.addItem(legend)
        return bounds.united(legend.sceneBoundingRect().adjusted(-margin, 0, margin, margin)), legend

    # ------------------------------------------------------------------ chrome and zoom
    def _update_chrome(self) -> None:
        self._empty.setVisible(not self._graph.nodes)
        self._sync_tools()
        self._place_overlays()

    def _sync_tools(self) -> None:
        """Enable the toolbar for what can be done now (no zoom beyond the limits, nothing on an empty diagram)."""
        has = bool(self._graph.nodes)
        bar = self._toolbar
        bar.zoom_in.setEnabled(has and self._zoom < ZOOM_MAX - 1e-9)
        bar.zoom_out.setEnabled(has and self._zoom > ZOOM_MIN + 1e-9)
        bar.fit.setEnabled(has)
        bar.legend.setEnabled(has)
        self._sync_legend_button()

    def _sync_legend_button(self) -> None:
        """The legend toggle shows the legend state; with nothing to show it is plainly off (and disabled)."""
        button = self._toolbar.legend
        want = self._legend_visible and bool(self._graph.nodes)
        if button.isChecked() != want:
            button.blockSignals(True)
            button.setChecked(want)
            button.blockSignals(False)

    def _place_overlays(self) -> None:
        fw = self.frameWidth()
        self._toolbar.setGeometry(fw, fw, self.width() - 2 * fw, TOOLBAR_HEIGHT)
        width = max(120, min(360, self.viewport().width() - 40))
        self._empty.setFixedWidth(width)
        self._empty.setFixedHeight(max(self._empty.heightForWidth(width), 24))
        self._empty.move((self.viewport().width() - width) // 2, (self.viewport().height() - self._empty.height()) // 2)
        self._fix_scrollbar()

    def _fix_scrollbar(self) -> None:
        """Start the vertical scroll bar below the toolbar strip (Qt lays it out over the full height).

        The toolbar lives in the viewport margin, which Qt applies to the viewport only. Without this the track
        runs through the toolbar, its thumb is painted over the legend button, and it is 40 px longer than the area
        it scrolls.
        """
        box = self._bar_box
        if self._fixing_bar or box is None:
            return
        top = self.frameWidth() + TOOLBAR_HEIGHT
        geometry = box.geometry()
        if geometry.top() < top <= geometry.bottom():
            self._fixing_bar = True
            try:
                box.setGeometry(geometry.x(), top, geometry.width(), geometry.bottom() - top + 1)
            finally:
                self._fixing_bar = False

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802 (Qt override)
        if self._bar_box is not None and watched is self._bar_box and event.type() in (QEvent.Type.Move, QEvent.Type.Resize):
            self._fix_scrollbar()
        return super().eventFilter(watched, event)

    @contextlib.contextmanager
    def _programmatic(self):
        """Scroll bar changes inside this block are the view's own (layout, fit, reveal), not the reader's."""
        self._busy += 1
        try:
            yield
        finally:
            self._busy -= 1

    def _on_scrolled(self, _value: int) -> None:
        """The reader scrolled (bar, touch pad, wheel, pan): in automatic mode, keep that position from now on."""
        if self._busy == 0 and self._mode == "auto" and self._graph.nodes:
            self._reading_moved = True

    def showEvent(self, event: QShowEvent) -> None:  # noqa: N802 (Qt override)
        super().showEvent(event)
        self._fix_scrollbar()
        if self.isWindow() and self.focusWidget() is None:
            self.setFocus(Qt.FocusReason.OtherFocusReason)  # a stand-alone window starts on the diagram, not on a button

    def resizeEvent(self, event: QResizeEvent) -> None:  # noqa: N802 (Qt override)
        with self._programmatic():
            super().resizeEvent(event)
            self._place_overlays()
            if self._graph.nodes and self._mode != "manual":
                self._apply_mode()

    def _fit_zoom(self) -> float:
        rect = self._scene.sceneRect()
        view = self.viewport().size()
        if rect.isEmpty() or view.width() <= 0 or view.height() <= 0:
            return 1.0
        # a few pixels of slack: a diagram that fills the viewport exactly would flicker scroll bars in and out
        return min((view.width() - 4) / rect.width(), (view.height() - 4) / rect.height())

    def _fit(self) -> None:
        self._set_zoom(min(max(self._fit_zoom(), ZOOM_MIN), 1.0))
        self.centerOn(self._scene.sceneRect().center())

    def _apply_mode(self, keep: QPointF | None = None) -> None:
        """Apply the zoom rule of the current mode; *keep* is the scene point to leave in the middle (if any)."""
        if not self._graph.nodes:
            return
        if self._mode == "fit":
            self._fit()
        elif self._mode == "auto":
            fit = self._fit_zoom()
            if fit >= FIT_READABLE:
                self._reading_moved = False
                self._set_zoom(min(fit, 1.0))
                self.centerOn(self._scene.sceneRect().center())
            else:
                self._set_zoom(1.0)
                if not self._reading_moved:
                    self._scroll_to_start()
                elif keep is not None:
                    self.centerOn(keep)
        elif keep is not None:
            self.centerOn(keep)

    def _scroll_to_start(self) -> None:
        """Show the top-right corner of the scene: that is where the flow begins."""
        rect = self._scene.sceneRect()
        view = self.viewport().size()
        self.centerOn(rect.right() - view.width() / (2 * self._zoom), rect.top() + view.height() / (2 * self._zoom))

    def _zoom_by(self, factor: float) -> None:
        if not self._graph.nodes:
            return
        self._mode = "manual"
        self._set_zoom(self._zoom * factor)

    def _set_zoom(self, zoom: float) -> None:
        zoom = min(max(zoom, ZOOM_MIN), ZOOM_MAX)
        self._zoom = zoom
        if abs(self.transform().m11() - zoom) > 1e-9:
            with self._programmatic():
                self.setTransform(QTransform.fromScale(zoom, zoom))
        self._toolbar.set_zoom(self._zoom)
        self._sync_tools()
        self.zoom_changed.emit(self._zoom)

    # ------------------------------------------------------------------ selection and navigation
    def _select(self, key: str | None, *, ensure_visible: bool = False) -> None:
        changed = key != self._selected
        self._selected = key
        for k, item in self._node_items.items():
            item.set_marked(k == key)
        if key is not None and ensure_visible:
            self._reveal(self.node_rect(key))
        if changed:
            self._announce_selection()
            self.selection_changed.emit(key)

    def _announce_selection(self) -> None:
        """Make the selection available to screen readers: the accessible name names the selected node."""
        name = t("flowchart.name")
        selected = self.describe_selection()
        if selected:
            name = t("flowchart.accessible_selected", name=name, node=selected)
        if name != self.accessibleName():
            self.setAccessibleName(name)
            if QAccessible.isActive():
                QAccessible.updateAccessibility(QAccessibleEvent(self, QAccessible.Event.NameChanged))

    def _reveal(self, rect: QRectF, margin: float = 40.0) -> None:
        """Scroll the least amount that shows *rect* (QGraphicsView.ensureVisible mis-scrolls right-to-left views).

        The wanted area is clipped to the scene, so a node at the border of a diagram that fits entirely asks for
        nothing; when the view does scroll in automatic mode, that position is kept (see ``_on_scrolled``).
        """
        seen = self.mapToScene(self.viewport().rect()).boundingRect()
        want = rect.adjusted(-margin, -margin, margin, margin).intersected(self._scene.sceneRect())
        dx = _shift_into(want.left(), want.right(), seen.left(), seen.right())
        dy = _shift_into(want.top(), want.bottom(), seen.top(), seen.bottom())
        if abs(dx) < 0.5 and abs(dy) < 0.5:
            return
        before = (self.horizontalScrollBar().value(), self.verticalScrollBar().value())
        with self._programmatic():
            self.centerOn(seen.center() + QPointF(dx, dy))
        if before != (self.horizontalScrollBar().value(), self.verticalScrollBar().value()) and self._mode == "auto":
            self._reading_moved = True

    def _neighbour(self, direction: str) -> str | None:
        """Key of the node reached by moving from the selection in *direction* (left/right/up/down), or None.

        Left / right follow the connectors of the selected node; when it has none in that direction, they step to
        the next / previous node in reading order, so every node can be reached from the keyboard.
        """
        cur = self._layout.nodes[self._selected] if self._selected else None
        if cur is None:
            return None
        nodes = self._layout.nodes
        if direction in ("up", "down"):
            sign = 1 if direction == "down" else -1
            options = [n for n in nodes.values() if n.layer == cur.layer and (n.row - cur.row) * sign > 0]
            return min(options, key=lambda n: (abs(n.row - cur.row), n.index)).key if options else None
        sign = 1 if direction == "left" else -1
        linked = {e.dst if e.src == cur.key else e.src for e in self._graph.edges if cur.key in (e.src, e.dst)}
        options = [nodes[k] for k in linked if k != cur.key and (nodes[k].layer - cur.layer) * sign > 0]
        if options:
            return min(options, key=lambda n: (abs(n.layer - cur.layer), abs(n.row - cur.row), n.index)).key
        at = self._order.index(cur.key) + sign
        return self._order[at] if 0 <= at < len(self._order) else None

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802 (Qt override)
        if self._handle_key(event):
            event.accept()
            return
        super().keyPressEvent(event)

    def _handle_key(self, event: QKeyEvent) -> bool:
        key = event.key()
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            return self._handle_zoom_key(key)
        if not self._graph.nodes:
            return False
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            if self._selected is None:
                return False
            self.node_clicked.emit(self._selected)
            return True
        names = {Qt.Key.Key_Left: "left", Qt.Key.Key_Right: "right", Qt.Key.Key_Up: "up", Qt.Key.Key_Down: "down"}
        if key in names:
            target = self._neighbour(names[key]) if self._selected else self._graph.nodes[0].key
            if target is not None:
                self._select(target, ensure_visible=True)
            return True
        if key in (Qt.Key.Key_Home, Qt.Key.Key_End):
            self._select(self._graph.nodes[0 if key == Qt.Key.Key_Home else -1].key, ensure_visible=True)
            return True
        return False

    def _handle_zoom_key(self, key: int) -> bool:
        if key in (Qt.Key.Key_Plus, Qt.Key.Key_Equal):
            self.zoom_in()
        elif key == Qt.Key.Key_Minus:
            self.zoom_out()
        elif key == Qt.Key.Key_0:
            self.reset_zoom()
        else:
            return False
        return True

    # ------------------------------------------------------------------ mouse
    def wheelEvent(self, event: QWheelEvent) -> None:  # noqa: N802 (Qt override)
        delta = event.angleDelta().y()
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            if delta and self._graph.nodes:
                self._wheel_zoom(delta, event.position().toPoint())
            event.accept()
            return
        vbar = self.verticalScrollBar()
        if vbar.maximum() <= vbar.minimum() and delta:
            self._scroll_flow(-delta)  # nothing scrolls vertically: the wheel moves along the flow instead
            event.accept()
            return
        super().wheelEvent(event)

    def _wheel_zoom(self, delta: int, pos: QPoint) -> None:
        """Zoom keeping the scene point under *pos* where it is."""
        self._mode = "manual"
        before = self.mapToScene(pos)
        self._set_zoom(self._zoom * ZOOM_STEP ** (delta / 120))
        after = self.mapToScene(pos)
        centre = self.mapToScene(self.viewport().rect().center())
        self.centerOn(centre + (before - after))

    def _scroll_flow(self, pixels: int) -> None:
        """Move the visible area by *pixels* viewport pixels along the flow (positive = towards later stages)."""
        centre = self.mapToScene(self.viewport().rect().center())
        self.centerOn(centre.x() - pixels / self._zoom, centre.y())

    def _node_at(self, pos: QPoint) -> str | None:
        for item in self.items(pos):
            if isinstance(item, _NodeItem):
                return item.key
        return None

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802 (Qt override)
        if event.button() != Qt.MouseButton.LeftButton:
            super().mousePressEvent(event)
            return
        self.setFocus(Qt.FocusReason.MouseFocusReason)
        self._press = event.position().toPoint()
        self._press_key = self._node_at(self._press)
        self._pan_origin = self.mapToScene(self.viewport().rect().center())
        self._dragged = False
        event.accept()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802 (Qt override)
        pos = event.position().toPoint()
        if self._press is not None and event.buttons() & Qt.MouseButton.LeftButton:
            delta = pos - self._press
            if self._dragged or delta.manhattanLength() > QApplication.startDragDistance():
                self._dragged = True
                self.viewport().setCursor(Qt.CursorShape.ClosedHandCursor)
                origin = self._pan_origin or QPointF()
                self.centerOn(origin.x() - delta.x() / self._zoom, origin.y() - delta.y() / self._zoom)
            event.accept()
            return
        cursor = Qt.CursorShape.PointingHandCursor if self._node_at(pos) else Qt.CursorShape.ArrowCursor
        self.viewport().setCursor(cursor)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802 (Qt override)
        if event.button() != Qt.MouseButton.LeftButton or self._press is None:
            super().mouseReleaseEvent(event)
            return
        pos = event.position().toPoint()
        dragged, pressed = self._dragged, self._press_key
        self._press, self._press_key, self._dragged = None, None, False
        self.viewport().unsetCursor()
        if not dragged:
            key = self._node_at(pos)
            if key == pressed:  # a click is press and release on the same node (or both on the background)
                self._select(key)
                if key is not None:
                    self.node_clicked.emit(key)
        event.accept()

    # ------------------------------------------------------------------ events
    def changeEvent(self, event: QEvent) -> None:  # noqa: N802 (Qt override)
        super().changeEvent(event)
        if event.type() in (QEvent.Type.ApplicationPaletteChange, QEvent.Type.PaletteChange):
            if theme.current().name != self._theme_name:
                self.refresh_theme()
