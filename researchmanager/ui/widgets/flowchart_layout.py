"""Deterministic layered layout and orthogonal edge routing for process diagrams (Qt-free, pure geometry).

``compute_layout(graph, metrics, label_sizes)`` turns a ``flow_model.FlowGraph`` into node rectangles and edge
polylines. The flowchart widget measures text, calls this once per graph and paints the result; tests check the
geometry directly (no overlap, edges leave and arrive on node borders, no edge crosses a node).

Reading direction is right to left: the first layer is the right-most column, flow moves towards smaller ``x``.

Algorithm (all steps are deterministic; ties are broken by node/edge order, never by hashing or randomness):

1. **Edge direction.** An edge is *forward* when its target comes later in the node list than its source. Only
   forward edges define the layers, so rework / reopen loops (which point back to earlier stages) never disturb the
   main flow. Layers are longest-path layers; a node without any edge continues the reading order (one column after
   the previous node), so an edge-less graph is a single row in list order.
2. **Rows.** Nodes in one layer are ordered by the row of their parent, then by edge kind (``advance`` first), then
   by list order. The first child continues on its parent's row, further children fan out *downwards*, so the
   topmost node of every column keeps a free path to the top lane and the bottom-most one to the bottom lane.
3. **Edges.** Between neighbouring layers an edge is a straight line or an elbow whose vertical part runs in a
   *channel* of the gap between the two columns (channels never contain nodes). Everything else (backward loops,
   skip edges that span several layers, self loops) is an *arc*: up/down from the node border to a *lane* above or
   below all nodes, along the lane, and back to the target. Arcs get lane levels by interval scheduling (the longer
   an arc, the higher its lane, so parallel loops have distinct radii) and ports ordered so nested arcs do not cross
   their own ends. If a node is covered on both sides by other nodes of its column (middle of a three-way fan),
   its arcs leave through the gap beside it instead, which is always free.
   Connectors that share a gap are ordered so that they cross as little as possible (a fan from one stage puts
   the farthest target next to the source, a join puts the nearest source next to the target). Where a gap holds a
   labelled elbow, its channels hug the source side and the rest of the gap is a *label zone* in front of the
   targets.
4. **Labels** sit on their own edge (opaque pill in the widget). Candidate positions are tried in order of
   preference and the first one that touches no node, no earlier label and no other connector wins; when none is
   clean the candidate with the fewest conflicts is used. Gaps grow to fit the labels of the connectors they hold.
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from researchmanager.ui.widgets.flow_model import FlowGraph

Point = tuple[float, float]
Rect = tuple[float, float, float, float]  # x, y, width, height

EPS = 1e-6
_BIG = 1e9
_KIND_PRIORITY = {"advance": 0, "branch": 1, "skip": 2, "rework": 3, "reopen": 3}
_ROUND = 2
ARROW_CLEAR = 14.0  # free run kept in front of an arrowhead (arrow 10 px plus air)
CORNER_CLEAR = 8.0  # rounded corner radius the painter uses; a label keeps this far from a channel
LABEL_PAD = 2.0  # clearance a label keeps from nodes, other labels and other connectors
_GRID = 96.0


@dataclass(frozen=True)
class Metrics:
    """Sizes in scene pixels. ``node_w`` / ``node_h`` are the uniform node size measured by the caller."""

    node_w: float
    node_h: float
    row_gap: float = 36.0
    gap_min: float = 52.0
    margin: float = 24.0
    lane_first: float = 32.0
    lane_step: float = 28.0
    port_step: float = 18.0
    channel_step: float = 12.0
    run_min: float = 18.0
    label_pad: float = 8.0
    corner: float = 10.0


@dataclass(frozen=True)
class PlacedNode:
    key: str
    kind: str
    index: int
    layer: int
    row: int
    x: float
    y: float
    w: float
    h: float

    @property
    def cx(self) -> float:
        return self.x + self.w / 2

    @property
    def cy(self) -> float:
        return self.y + self.h / 2

    @property
    def right(self) -> float:
        return self.x + self.w

    @property
    def bottom(self) -> float:
        return self.y + self.h

    @property
    def rect(self) -> Rect:
        return (self.x, self.y, self.w, self.h)


@dataclass(frozen=True)
class PlacedEdge:
    """One routed edge. ``points`` is an orthogonal polyline from the source border to the target border.

    ``mode``: straight | elbow | vertical | arc | gap | gap_arc. ``backward`` is true when the edge points against the
    reading direction (target in the same or an earlier column): these are the rework / reopen style loops.
    ``side`` is "top"/"bottom" for arcs; ``lane`` is the arc's level (0 = closest to the nodes).
    """

    index: int
    src: str
    dst: str
    kind: str
    label: str
    points: tuple[Point, ...]
    mode: str
    backward: bool
    side: str | None = None
    lane: int | None = None
    label_rect: Rect | None = None


@dataclass(frozen=True)
class Layout:
    nodes: dict[str, PlacedNode] = field(default_factory=dict)
    edges: tuple[PlacedEdge, ...] = ()
    bounds: Rect = (0.0, 0.0, 0.0, 0.0)
    layers: int = 0
    rows: int = 0
    lanes_top: int = 0
    lanes_bottom: int = 0


# ----------------------------------------------------------------------------------------------- geometry helpers


def _r(value: float) -> float:
    return round(value, _ROUND)


def rect_union(rects: Sequence[Rect]) -> Rect:
    x0 = min(r[0] for r in rects)
    y0 = min(r[1] for r in rects)
    x1 = max(r[0] + r[2] for r in rects)
    y1 = max(r[1] + r[3] for r in rects)
    return (x0, y0, x1 - x0, y1 - y0)


def rects_overlap(a: Rect, b: Rect, pad: float = 0.0) -> bool:
    """True when the rectangles share interior area (touching edges do not count; *pad* inflates both)."""
    return (
        a[0] - pad < b[0] + b[2] + pad - EPS
        and b[0] - pad < a[0] + a[2] + pad - EPS
        and a[1] - pad < b[1] + b[3] + pad - EPS
        and b[1] - pad < a[1] + a[3] + pad - EPS
    )


def segment_hits_rect_interior(p: Point, q: Point, rect: Rect, shrink: float = 0.5) -> bool:
    """Does the axis-parallel segment pass through the interior of *rect* (shrunk by *shrink*)?"""
    x0, y0 = rect[0] + shrink, rect[1] + shrink
    x1, y1 = rect[0] + rect[2] - shrink, rect[1] + rect[3] - shrink
    if x0 >= x1 or y0 >= y1:
        return False
    sx0, sx1 = min(p[0], q[0]), max(p[0], q[0])
    sy0, sy1 = min(p[1], q[1]), max(p[1], q[1])
    return sx1 > x0 and sx0 < x1 and sy1 > y0 and sy0 < y1


def border_point(node: PlacedNode, side: str, offset: float = 0.0) -> Point:
    """Point on the node's outline on *side* ("L", "R", "T", "B"), *offset* along that side (y for L/R, x for T/B).

    Rectangles and pills touch their bounding box; a diamond's outline is inside it, so the point is computed on the
    diamond edge.
    """
    hw, hh = node.w / 2, node.h / 2
    if node.kind == "decision":
        if side in ("L", "R"):
            dx = hw * (1 - min(abs(offset), hh) / hh)
            return (_r(node.cx + (dx if side == "R" else -dx)), _r(node.cy + offset))
        dy = hh * (1 - min(abs(offset), hw) / hw)
        return (_r(node.cx + offset), _r(node.cy + (dy if side == "B" else -dy)))
    if side == "L":
        return (_r(node.x), _r(node.cy + offset))
    if side == "R":
        return (_r(node.right), _r(node.cy + offset))
    if side == "T":
        return (_r(node.cx + offset), _r(node.y))
    return (_r(node.cx + offset), _r(node.bottom))


def on_outline(node: PlacedNode, p: Point, tol: float = 0.05) -> bool:
    """Is *p* on the node's outline (the diamond edge for decisions, the bounding box otherwise)?"""
    hw, hh = node.w / 2, node.h / 2
    dx, dy = p[0] - node.cx, p[1] - node.cy
    if node.kind == "decision":
        return abs(abs(dx) / hw + abs(dy) / hh - 1.0) <= tol / min(hw, hh)
    on_x = abs(abs(dx) - hw) <= tol and abs(dy) <= hh + tol
    on_y = abs(abs(dy) - hh) <= tol and abs(dx) <= hw + tol
    return on_x or on_y


def _port_limit(node: PlacedNode, corner: float) -> float:
    """Largest port offset along a top/bottom border that is still on the straight part of the outline."""
    if node.kind == "decision":
        return node.w / 2 * 0.6
    radius = node.h / 2 if node.kind in ("start", "end") else corner
    return max(0.0, node.w / 2 - radius - 4)


def port_offsets(node: PlacedNode, count: int, step: float, corner: float) -> list[float]:
    """Offsets for *count* ports centred on the border, spaced by *step* (squeezed to fit the straight part)."""
    if count <= 1:
        return [0.0] * count
    limit = _port_limit(node, corner)
    step = min(step, 2 * limit / (count - 1)) if limit > 0 else 0.0
    return [(i - (count - 1) / 2) * step for i in range(count)]


# ----------------------------------------------------------------------------------------------- the builder


@dataclass(frozen=True)
class _Request:
    """One connector (or a fan of them) that needs a vertical channel in a gap.

    ``lo``/``hi`` is the vertical span of the channel; ``runs`` are the horizontal runs that meet it, as
    ``(row y, side)`` with side "R" for a run from the gap's right boundary to the channel and "L" for one from the
    channel to the gap's left boundary (flow reads right to left, so "R" is the source side of a forward edge).
    """

    group: object
    lo: float
    hi: float
    runs: tuple[tuple[float, str], ...]


@dataclass
class _Arc:
    idx: int
    src: str
    dst: str
    mode: str  # arc | gap_arc
    side: str
    lo: float
    hi: float
    level: int = 0


class _Builder:
    """One layout run. Methods are the steps of the algorithm in the order ``run`` calls them."""

    def __init__(self, graph: FlowGraph, m: Metrics, label_sizes: Mapping[int, tuple[float, float]]) -> None:
        self.g = graph
        self.m = m
        self.sizes = label_sizes
        self.index = {n.key: i for i, n in enumerate(graph.nodes)}
        self.kind = {n.key: n.kind for n in graph.nodes}
        self.layer: dict[str, int] = {}
        self.row: dict[str, int] = {}
        self.fwd_pred: dict[str, list[int]] = defaultdict(list)  # edge indexes by target
        self.touched: set[str] = set()
        self.col_rows: dict[int, list[int]] = defaultdict(list)
        self.mode: dict[int, str] = {}
        self.arcs: dict[int, _Arc] = {}
        self.ports: dict[tuple[str, str, int, str], float] = {}  # (node, side, edge, role) -> offset
        self.requests: dict[int, list[_Request]] = defaultdict(list)  # gap -> channel requests
        self.channel: dict[tuple[int, object], int] = {}
        self.channels_in_gap: dict[int, int] = {}
        self.label_need: dict[int, float] = defaultdict(float)
        self.u_start: dict[int, float] = {}
        self.gap_start: dict[int, float] = {}
        self.gap_width: dict[int, float] = {}
        self.total_u = 0.0

    # ---- 1. layers
    def assign_layers(self) -> None:
        g = self.g
        for i, e in enumerate(g.edges):
            if e.src != e.dst:
                self.touched.update((e.src, e.dst))
            if self.index[e.dst] > self.index[e.src]:
                self.fwd_pred[e.dst].append(i)
        previous: str | None = None
        for node in g.nodes:
            preds = self.fwd_pred.get(node.key)
            if preds:
                self.layer[node.key] = max(self.layer[g.edges[i].src] for i in preds) + 1
            elif node.key not in self.touched and previous is not None:
                self.layer[node.key] = self.layer[previous] + 1
            else:
                self.layer[node.key] = 0
            previous = node.key

    # ---- 2. rows
    def _preference(self, key: str) -> tuple[int, int]:
        edges = [self.g.edges[i] for i in self.fwd_pred.get(key, ())]
        if not edges:
            return (0, 0)
        parent = min({e.src for e in edges}, key=lambda s: (self.row[s], -self.layer[s], self.index[s]))
        priority = min(_KIND_PRIORITY[e.kind] for e in edges if e.src == parent)
        return (self.row[parent], priority)

    def assign_rows(self) -> None:
        by_layer: dict[int, list[str]] = defaultdict(list)
        for node in self.g.nodes:
            by_layer[self.layer[node.key]].append(node.key)
        taken: set[tuple[int, int]] = set()
        for lay in sorted(by_layer):
            order = sorted(
                (*self._preference(k), self.index[k], k) for k in by_layer[lay]
            )
            for pref, _prio, _idx, key in order:
                row = pref
                while (lay, row) in taken:
                    row += 1
                taken.add((lay, row))
                self.row[key] = row
                self.col_rows[lay].append(row)
        for rows in self.col_rows.values():
            rows.sort()

    # ---- 3. classify edges, arcs, lanes
    def _clear(self, key: str, side: str) -> bool:
        rows = self.col_rows[self.layer[key]]
        return self.row[key] == (rows[0] if side == "top" else rows[-1])

    def _delta(self, e_idx: int) -> int:
        e = self.g.edges[e_idx]
        return self.layer[e.dst] - self.layer[e.src]

    def classify(self) -> None:
        for i, e in enumerate(self.g.edges):
            delta = self._delta(i)
            if delta == 1:
                self.mode[i] = "straight" if self.row[e.src] == self.row[e.dst] else "elbow"
            elif e.src != e.dst and delta == 0:
                self.mode[i] = self._same_column_mode(e.src, e.dst)
            else:
                self._classify_arc(i, delta)

    def _same_column_mode(self, src: str, dst: str) -> str:
        rows = self.col_rows[self.layer[src]]
        if abs(rows.index(self.row[src]) - rows.index(self.row[dst])) == 1:
            return "vertical"
        return "gap"

    def _classify_arc(self, i: int, delta: int) -> None:
        e = self.g.edges[i]
        prefs = ("bottom", "top") if delta <= 0 else ("top", "bottom")
        la, lb = self.layer[e.src], self.layer[e.dst]
        for side in prefs:
            if self._clear(e.src, side) and self._clear(e.dst, side):
                self.mode[i] = "arc"
                self.arcs[i] = _Arc(i, e.src, e.dst, "arc", side, float(min(la, lb)), float(max(la, lb)))
                return
        if delta == -1:
            self.mode[i] = "gap"
            return
        self.mode[i] = "gap_arc"
        if delta >= 2:
            lo, hi = la + 0.5, lb - 0.5
        elif delta <= -2:
            lo, hi = lb + 0.5, la - 0.5
        else:
            lo, hi = la - 0.5, la + 0.5
        self.arcs[i] = _Arc(i, e.src, e.dst, "gap_arc", prefs[0], lo, hi)

    def schedule_lanes(self) -> None:
        for side in ("top", "bottom"):
            arcs = sorted((a for a in self.arcs.values() if a.side == side), key=lambda a: (a.hi - a.lo, a.idx))
            levels: list[list[_Arc]] = []
            for arc in arcs:
                for level, placed in enumerate(levels):
                    if all(arc.hi < o.lo - EPS or arc.lo > o.hi + EPS for o in placed):
                        placed.append(arc)
                        arc.level = level
                        break
                else:
                    arc.level = len(levels)
                    levels.append([arc])

    def lane_offsets(self, pitch: float, step: float) -> dict[int, float]:
        """Arc height per edge, relative to the top of row 0 (negative = above the nodes).

        A lane clears the nodes of the columns the arc spans (not of the whole diagram), so a loop around one
        stage stays close to it. Arcs that overlap keep at least *step* between their lanes, higher levels outside.
        """
        m = self.m
        ys: dict[int, float] = {}
        for side in ("top", "bottom"):
            done: list[_Arc] = []
            for arc in sorted((a for a in self.arcs.values() if a.side == side), key=lambda a: (a.level, a.idx)):
                cols = [k for k in self.col_rows if math.floor(arc.lo + EPS) <= k <= math.ceil(arc.hi - EPS)]
                clash = [ys[o.idx] for o in done if not (arc.hi < o.lo - EPS or arc.lo > o.hi + EPS)]
                if side == "top":
                    y = min(self.col_rows[k][0] for k in cols) * pitch - m.lane_first
                    ys[arc.idx] = min([y, *(c - step for c in clash)])
                else:
                    y = max(self.col_rows[k][-1] * pitch + m.node_h for k in cols) + m.lane_first
                    ys[arc.idx] = max([y, *(c + step for c in clash)])
                done.append(arc)
        return ys

    def assign_ports(self, nodes_by_key: Mapping[str, PlacedNode]) -> None:
        """Order the ports on each node's top/bottom border so nested arcs do not cross their own ends."""
        groups: dict[tuple[str, str], list[tuple[int, int, int, int, str]]] = defaultdict(list)
        for arc in self.arcs.values():
            if arc.mode != "arc":
                continue
            e = self.g.edges[arc.idx]
            for role, key, other in (("src", e.src, e.dst), ("dst", e.dst, e.src)):
                here, there = self.layer[key], self.layer[other]
                heading = 1 if there < here else -1 if there > here else (1 if role == "src" else -1)
                order = arc.level if heading < 0 else -arc.level
                groups[(key, "T" if arc.side == "top" else "B")].append((heading, order, arc.idx, 0, role))
        for i, e in enumerate(self.g.edges):
            if self.mode[i] == "vertical":
                upper_first = self.row[e.src] < self.row[e.dst]
                groups[(e.src, "B" if upper_first else "T")].append((0, 0, i, 0, "src"))
                groups[(e.dst, "T" if upper_first else "B")].append((0, 0, i, 0, "dst"))
        for (key, side), items in groups.items():
            items.sort()
            offsets = port_offsets(nodes_by_key[key], len(items), self.m.port_step, self.m.corner)
            for (_h, _o, idx, _z, role), off in zip(items, offsets, strict=True):
                self.ports[(key, side, idx, role)] = off

    # ---- 4. channels and column positions
    def _row_y(self, key: str) -> float:
        return self.row[key] * (self.m.node_h + self.m.row_gap)  # only the order of rows matters here

    def collect_requests(self) -> None:
        for i, e in enumerate(self.g.edges):
            mode = self.mode[i]
            sy, dy = self._row_y(e.src), self._row_y(e.dst)
            lo, hi = min(sy, dy), max(sy, dy)
            labelled = bool(e.label) and i in self.sizes
            if mode in ("straight", "elbow") and labelled:
                self.label_need[self.layer[e.dst]] = max(self.label_need[self.layer[e.dst]], self.sizes[i][0])
            if mode == "elbow":
                group = ("fan", e.src) if not e.label else ("edge", i)
                self.requests[self.layer[e.dst]].append(_Request(group, lo, hi, ((sy, "R"), (dy, "L"))))
            elif mode == "gap":
                same_column = self.layer[e.src] == self.layer[e.dst]
                gap = self.layer[e.src] + 1 if same_column else self.layer[e.src]
                runs = ((sy, "R"), (dy, "R")) if same_column else ((sy, "L"), (dy, "R"))
                self.requests[gap].append(_Request(("edge", i), lo, hi, runs))
                if labelled:
                    self.label_need[gap] = max(self.label_need[gap], self.sizes[i][0])
            elif mode == "gap_arc":
                arc = self.arcs[i]
                far = -_BIG if arc.side == "top" else _BIG
                exit_gap, entry_gap = self._gap_arc_gaps(i)
                forward = self.layer[e.dst] >= self.layer[e.src]
                self.requests[exit_gap].append(
                    _Request(("exit", i), min(sy, far), max(sy, far), ((sy, "R" if forward else "L"),))
                )
                self.requests[entry_gap].append(
                    _Request(("entry", i), min(dy, far), max(dy, far), ((dy, "L" if forward else "R"),))
                )

    def _gap_arc_gaps(self, i: int) -> tuple[int, int]:
        """(exit gap, entry gap): gap k lies between column k-1 (right) and column k (left)."""
        e = self.g.edges[i]
        la, lb = self.layer[e.src], self.layer[e.dst]
        if lb - la >= 2:
            return la + 1, lb
        if lb - la <= -2:
            return la, lb + 1
        return la + 1, la  # self loop: leave on the left, come back on the right

    def assign_channels(self) -> None:
        for gap, items in self.requests.items():
            merged = self._merge_groups(items)
            ordered = sorted(merged.values(), key=lambda r: (r.lo, r.hi, str(r.group)))
            columns: list[list[_Request]] = []
            ends: list[float] = []
            for req in ordered:
                for c, end in enumerate(ends):
                    if req.lo > end + EPS:
                        ends[c] = req.hi
                        columns[c].append(req)
                        break
                else:
                    ends.append(req.hi)
                    columns.append([req])
            for c, column in enumerate(_order_columns(columns)):
                for req in column:
                    self.channel[(gap, req.group)] = c
            self.channels_in_gap[gap] = len(columns)

    @staticmethod
    def _merge_groups(items: Sequence[_Request]) -> dict[object, _Request]:
        """Requests of one group (a fan of unlabelled edges from one stage) share a single channel."""
        merged: dict[object, _Request] = {}
        for req in items:
            cur = merged.get(req.group)
            if cur is None:
                merged[req.group] = req
            else:
                merged[req.group] = _Request(
                    req.group, min(cur.lo, req.lo), max(cur.hi, req.hi), tuple(dict.fromkeys((*cur.runs, *req.runs)))
                )
        return merged

    def place_columns(self) -> None:
        m = self.m
        n = max(self.layer.values()) + 1
        u = m.margin
        for k in range(n + 1):
            count = self.channels_in_gap.get(k, 0)
            spread = max(count - 1, 0) * m.channel_step
            width = 0.0
            if self.in_zone(k):  # channels on the source side, then room for the label in front of the targets
                label_run = self.label_need.get(k, 0.0) + CORNER_CLEAR + ARROW_CLEAR + 2 * LABEL_PAD
                width = max(2 * m.run_min + spread, m.run_min + spread + label_run)
            elif count or self.label_need.get(k):
                width = max(2 * m.run_min + spread, self.label_need.get(k, 0.0) + 2 * m.label_pad + spread)
            if 0 < k < n:
                width = max(width, m.gap_min)
            self.gap_start[k], self.gap_width[k] = u, width
            u += width
            if k < n:
                self.u_start[k] = u
                u += m.node_w
        self.total_u = u + m.margin

    def x_of_u(self, u: float) -> float:
        return self.total_u - u

    def in_zone(self, gap: int) -> bool:
        """Does *gap* hold channels and labels? Then the channels hug the source side and the labels get a zone."""
        return bool(self.channels_in_gap.get(gap)) and self.label_need.get(gap, 0.0) > 0

    def column_x(self, layer: int) -> float:
        return self.x_of_u(self.u_start[layer] + self.m.node_w)

    def channel_x(self, gap: int, group: object) -> float:
        count = self.channels_in_gap[gap]
        c = self.channel[(gap, group)]
        if self.in_zone(gap):
            return _r(self.x_of_u(self.gap_start[gap] + self.m.run_min + c * self.m.channel_step))
        centre = self.gap_start[gap] + self.gap_width[gap] / 2
        return _r(self.x_of_u(centre + (c - (count - 1) / 2) * self.m.channel_step))


def _simplify(points: list[Point]) -> tuple[Point, ...]:
    """Drop repeated points and the middle point of collinear triples."""
    cleaned: list[Point] = []
    for p in points:
        if not cleaned or abs(cleaned[-1][0] - p[0]) > EPS or abs(cleaned[-1][1] - p[1]) > EPS:
            cleaned.append((_r(p[0]), _r(p[1])))
    out: list[Point] = []
    for p in cleaned:
        while len(out) >= 2 and _collinear(out[-2], out[-1], p):
            out.pop()
        out.append(p)
    return tuple(out)


def _collinear(a: Point, b: Point, c: Point) -> bool:
    return (abs(a[0] - b[0]) < EPS and abs(b[0] - c[0]) < EPS) or (abs(a[1] - b[1]) < EPS and abs(b[1] - c[1]) < EPS)


_ORDER_LIMIT = 80  # more channel columns than this keep their first-fit order (the search is quadratic)


def _crossings(first: _Request, second: _Request) -> int:
    """Crossings between two channels of one gap when *first* lies nearer the right boundary than *second*.

    The runs of *first* that head left pass the channel of *second*, the runs of *second* that come from the right
    pass the channel of *first*; they cross when the row lies strictly inside the other channel's vertical span.
    """
    n = sum(1 for row, side in first.runs if side == "L" and second.lo < row < second.hi)
    return n + sum(1 for row, side in second.runs if side == "R" and first.lo < row < first.hi)


def _column_cost(first: Sequence[_Request], second: Sequence[_Request]) -> int:
    return sum(_crossings(a, b) for a in first for b in second)


def _order_columns(columns: list[list[_Request]]) -> list[list[_Request]]:
    """Order the channel columns of a gap (right to left) so that connectors cross as little as possible.

    Each column is inserted where it costs the fewest crossings against the columns already placed; ties keep the
    first-fit order, so a gap without a crossing preference is left alone.
    """
    if len(columns) < 2 or len(columns) > _ORDER_LIMIT:
        return columns
    placed: list[list[_Request]] = []
    for col in columns:
        best_pos, best_cost = len(placed), None
        for pos in range(len(placed), -1, -1):  # the end first: a tie keeps the original order
            cost = sum(_column_cost(o, col) for o in placed[:pos]) + sum(_column_cost(col, o) for o in placed[pos:])
            if best_cost is None or cost < best_cost:
                best_pos, best_cost = pos, cost
        placed.insert(best_pos, col)
    return placed


# ----------------------------------------------------------------------------------------------- public entry


def compute_layout(
    graph: FlowGraph, metrics: Metrics, label_sizes: Mapping[int, tuple[float, float]] | None = None
) -> Layout:
    """Lay out *graph*. ``label_sizes[i]`` is the (width, height) of the label of ``graph.edges[i]`` (0 labels: {})."""
    if not graph.nodes:
        return Layout()
    b = _Builder(graph, metrics, label_sizes or {})
    b.assign_layers()
    b.assign_rows()
    b.classify()
    b.schedule_lanes()
    b.collect_requests()
    b.assign_channels()
    b.place_columns()
    return _finish(b)


def _finish(b: _Builder) -> Layout:
    m = b.m
    label_h = max((s[1] for s in b.sizes.values()), default=0.0)
    lane_step = max(m.lane_step, label_h + 10)
    top_levels = max((a.level + 1 for a in b.arcs.values() if a.side == "top"), default=0)
    bottom_levels = max((a.level + 1 for a in b.arcs.values() if a.side == "bottom"), default=0)
    pitch = m.node_h + max(m.row_gap, label_h + 14)
    offsets = b.lane_offsets(pitch, lane_step)
    top_space = m.margin + max([0.0, *(-y for i, y in offsets.items() if b.arcs[i].side == "top")])
    placed: dict[str, PlacedNode] = {}
    for node in b.g.nodes:
        key = node.key
        placed[key] = PlacedNode(
            key=key, kind=node.kind, index=b.index[key], layer=b.layer[key], row=b.row[key],
            x=_r(b.column_x(b.layer[key])), y=_r(top_space + b.row[key] * pitch), w=m.node_w, h=m.node_h,
        )
    b.assign_ports(placed)
    lane_ys = {i: _r(top_space + y) for i, y in offsets.items()}
    raw: list[tuple[int, tuple[Point, ...], str, str | None, int | None]] = []
    for i in range(len(b.g.edges)):
        pts, side, lane = _route(b, placed, i, lane_ys)
        raw.append((i, pts, b.mode[i], side, lane))
    placer = _LabelPlacer(list(placed.values()), [(i, pts) for i, pts, _m, _s, _l in raw])
    edges: list[PlacedEdge] = []
    for i, pts, mode, side, lane in raw:
        e = b.g.edges[i]
        rect = placer.place(i, pts, mode, b.sizes.get(i), side) if e.label else None
        backward = b._delta(i) <= 0
        edges.append(PlacedEdge(i, e.src, e.dst, e.kind, e.label, pts, mode, backward, side, lane, rect))
    return _normalise(placed, edges, m, b, top_levels, bottom_levels)


def _normalise(
    placed: dict[str, PlacedNode], edges: list[PlacedEdge], m: Metrics, b: _Builder, tops: int, bottoms: int
) -> Layout:
    """Shift everything so the padded bounding box starts at (0, 0)."""
    rects: list[Rect] = [n.rect for n in placed.values()]
    for e in edges:
        xs = [p[0] for p in e.points]
        ys = [p[1] for p in e.points]
        rects.append((min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys)))
        if e.label_rect:
            rects.append(e.label_rect)
    bx, by, bw, bh = rect_union(rects)
    dx, dy = m.margin - bx, m.margin - by
    shifted = {
        k: PlacedNode(n.key, n.kind, n.index, n.layer, n.row, _r(n.x + dx), _r(n.y + dy), n.w, n.h)
        for k, n in placed.items()
    }
    out: list[PlacedEdge] = []
    for e in edges:
        pts = tuple((_r(x + dx), _r(y + dy)) for x, y in e.points)
        lr = (_r(e.label_rect[0] + dx), _r(e.label_rect[1] + dy), e.label_rect[2], e.label_rect[3]) if e.label_rect else None
        out.append(PlacedEdge(e.index, e.src, e.dst, e.kind, e.label, pts, e.mode, e.backward, e.side, e.lane, lr))
    return Layout(
        nodes=shifted, edges=tuple(out), bounds=(0.0, 0.0, _r(bw + 2 * m.margin), _r(bh + 2 * m.margin)),
        layers=max(b.layer.values()) + 1, rows=max(b.row.values()) + 1, lanes_top=tops, lanes_bottom=bottoms,
    )


# ----------------------------------------------------------------------------------------------- routing


def _route(b: _Builder, nodes: Mapping[str, PlacedNode], i: int, lane_ys: Mapping[int, float]):
    e = b.g.edges[i]
    s, d = nodes[e.src], nodes[e.dst]
    mode = b.mode[i]
    side = lane = None
    if mode in ("straight", "elbow"):
        pts = _route_forward(b, i, s, d)
    elif mode == "vertical":
        pts = _route_vertical(b, i, s, d)
    elif mode == "arc":
        arc = b.arcs[i]
        pts = _route_arc(b, arc, s, d, lane_ys[i])
        side, lane = arc.side, arc.level
    elif mode == "gap":
        pts = _route_gap(b, i, s, d)
    else:
        arc = b.arcs[i]
        pts = _route_gap_arc(b, arc, s, d, lane_ys[i])
        side, lane = arc.side, arc.level
    return _simplify(pts), side, lane


def _route_forward(b: _Builder, i: int, s: PlacedNode, d: PlacedNode) -> list[Point]:
    e = b.g.edges[i]
    sp, dp = border_point(s, "L"), border_point(d, "R")
    if abs(sp[1] - dp[1]) < EPS:
        return [sp, dp]
    group = ("fan", e.src) if not e.label else ("edge", i)
    xc = b.channel_x(d.layer, group)
    return [sp, (xc, sp[1]), (xc, dp[1]), dp]


def _route_vertical(b: _Builder, i: int, s: PlacedNode, d: PlacedNode) -> list[Point]:
    upper_first = s.row < d.row
    so = b.ports[(s.key, "B" if upper_first else "T", i, "src")]
    do = b.ports[(d.key, "T" if upper_first else "B", i, "dst")]
    return [border_point(s, "B" if upper_first else "T", so), border_point(d, "T" if upper_first else "B", do)]


def _route_arc(b: _Builder, arc: _Arc, s: PlacedNode, d: PlacedNode, y: float) -> list[Point]:
    port = "T" if arc.side == "top" else "B"
    sp = border_point(s, port, b.ports[(s.key, port, arc.idx, "src")])
    dp = border_point(d, port, b.ports[(d.key, port, arc.idx, "dst")])
    return [sp, (sp[0], y), (dp[0], y), dp]


def _route_gap(b: _Builder, i: int, s: PlacedNode, d: PlacedNode) -> list[Point]:
    """Edge between neighbouring columns against the reading direction, or inside one column, through a gap."""
    group = ("edge", i)
    if s.layer == d.layer:  # same column: C-shaped connector in the gap on the left of the column
        sp, dp = border_point(s, "L"), border_point(d, "L")
        gap = s.layer + 1
    else:  # d is the right-hand neighbour of s
        sp, dp = border_point(s, "R"), border_point(d, "L")
        gap = s.layer
    if abs(sp[1] - dp[1]) < EPS:
        return [sp, dp]
    xc = b.channel_x(gap, group)
    return [sp, (xc, sp[1]), (xc, dp[1]), dp]


def _route_gap_arc(b: _Builder, arc: _Arc, s: PlacedNode, d: PlacedNode, y: float) -> list[Point]:
    exit_gap, entry_gap = b._gap_arc_gaps(arc.idx)
    forward = d.layer >= s.layer
    sp = border_point(s, "L" if forward else "R")
    dp = border_point(d, "R" if forward else "L")
    xs = b.channel_x(exit_gap, ("exit", arc.idx))
    xd = b.channel_x(entry_gap, ("entry", arc.idx))
    return [sp, (xs, sp[1]), (xs, y), (xd, y), (xd, dp[1]), dp]


# ----------------------------------------------------------------------------------------------- labels


class _Grid:
    """Uniform grid over bounding boxes: which stored boxes lie near a rectangle?"""

    def __init__(self) -> None:
        self._cells: dict[tuple[int, int], list[int]] = defaultdict(list)
        self._items: list[tuple[Rect, object]] = []

    @staticmethod
    def _cells_of(box: Rect, pad: float):
        x0, x1 = math.floor((box[0] - pad) / _GRID), math.floor((box[0] + box[2] + pad) / _GRID)
        y0, y1 = math.floor((box[1] - pad) / _GRID), math.floor((box[1] + box[3] + pad) / _GRID)
        return ((cx, cy) for cx in range(x0, x1 + 1) for cy in range(y0, y1 + 1))

    def add(self, box: Rect, payload: object) -> None:
        index = len(self._items)
        self._items.append((box, payload))
        for cell in self._cells_of(box, 0.0):
            self._cells[cell].append(index)

    def near(self, rect: Rect, pad: float = 0.0) -> list[object]:
        seen: set[int] = set()
        for cell in self._cells_of(rect, pad):
            seen.update(self._cells.get(cell, ()))
        return [self._items[i][1] for i in sorted(seen)]


def _segment_box(p: Point, q: Point) -> Rect:
    return (min(p[0], q[0]), min(p[1], q[1]), abs(p[0] - q[0]), abs(p[1] - q[1]))


class _LabelPlacer:
    """Chooses the rectangle of every edge label (see the module docstring, step 4).

    A candidate is judged by what it would hide: nodes (heavy), earlier labels, the arrowhead of its own edge and
    parts of other connectors. The first candidate without any conflict wins; otherwise the cheapest one does.
    """

    NODE, LABEL, HEAD, CONNECTOR = 100, 20, 6, 3

    def __init__(self, nodes: Sequence[PlacedNode], routes: Sequence[tuple[int, Sequence[Point]]]) -> None:
        self._nodes, self._labels, self._segments = _Grid(), _Grid(), _Grid()
        for n in nodes:
            self._nodes.add(n.rect, n.rect)
        for index, points in routes:
            for p, q in zip(points, points[1:], strict=False):
                self._segments.add(_segment_box(p, q), (index, p, q))

    def place(
        self, index: int, points: Sequence[Point], mode: str, size: tuple[float, float] | None, side: str | None
    ) -> Rect | None:
        if size is None:
            return None
        head = _head_zone(points)
        best: tuple[int, Rect] | None = None
        for rect in _label_candidates(points, mode, size, side):
            cost = self._cost(rect, index, head)
            if best is None or cost < best[0]:
                best = (cost, rect)
            if cost == 0:
                break
        assert best is not None  # noqa: S101 (every mode yields at least one candidate)
        self._labels.add(best[1], best[1])
        return best[1]

    def _cost(self, rect: Rect, index: int, head: Rect) -> int:
        cost = 0
        pad = LABEL_PAD
        cost += self.NODE * sum(1 for o in self._nodes.near(rect, pad) if rects_overlap(rect, o, pad))
        cost += self.LABEL * sum(1 for o in self._labels.near(rect, pad) if rects_overlap(rect, o, pad))
        if rects_overlap(rect, head):
            cost += self.HEAD
        for j, p, q in self._segments.near(rect, pad + 1):
            if j != index and segment_hits_rect_interior(p, q, rect, shrink=-(pad + 1)):
                cost += self.CONNECTOR
        return cost


def _head_zone(points: Sequence[Point]) -> Rect:
    """The area an edge's arrowhead occupies (a label there would hide the direction of the connector)."""
    (x0, y0), (x1, y1) = points[-2], points[-1]
    length = math.hypot(x1 - x0, y1 - y0) or 1.0
    bx, by = x1 - (x1 - x0) / length * ARROW_CLEAR, y1 - (y1 - y0) / length * ARROW_CLEAR
    return (min(x1, bx) - 5, min(y1, by) - 5, abs(x1 - bx) + 10, abs(y1 - by) + 10)


def _at(cx: float, cy: float, size: tuple[float, float]) -> Rect:
    return (_r(cx - size[0] / 2), _r(cy - size[1] / 2), size[0], size[1])


_COARSE = (0.5, 0.35, 0.65, 0.2, 0.8)
_FINE = (0.45, 0.55, 0.4, 0.6, 0.3, 0.7, 0.25, 0.75, 0.15, 0.85, 0.1, 0.9)


def _spots(pairs: Sequence[tuple[Point, Point]], size: tuple[float, float], fracs: Sequence[float]):
    """(centre x, centre y, horizontal) for each fraction of each segment on which the label fits, longest first."""
    w, h = size
    for p, q in pairs:
        horizontal = abs(p[1] - q[1]) < EPS
        length = abs(p[0] - q[0]) + abs(p[1] - q[1])
        if length < (w if horizontal else h) + 8:
            continue
        for frac in fracs:
            yield p[0] + (q[0] - p[0]) * frac, p[1] + (q[1] - p[1]) * frac, horizontal


def _beside(spot: tuple[float, float, bool], size: tuple[float, float]) -> list[Rect]:
    """The label next to the line instead of on it: above and below a horizontal run, left and right of a vertical."""
    cx, cy, horizontal = spot
    w, h = size
    if horizontal:
        return [_at(cx, cy - (h / 2 + 4), size), _at(cx, cy + (h / 2 + 4), size)]
    return [_at(cx + (w / 2 + 6), cy, size), _at(cx - (w / 2 + 6), cy, size)]


def _label_candidates(points: Sequence[Point], mode: str, size: tuple[float, float], side: str | None) -> list[Rect]:
    """Candidate rectangles for a label of *size* on a connector, most preferred first."""
    w, h = size
    out: list[Rect] = []
    pairs = list(zip(points, points[1:], strict=False))
    by_length = sorted(pairs, key=lambda s: -(abs(s[0][0] - s[1][0]) + abs(s[0][1] - s[1][1])))
    if mode == "straight":  # above the line, then below it, sliding along the gap
        (x0, y0), (x1, _y1) = points[0], points[-1]
        for frac in (0.5, *_COARSE[1:], *_FINE):
            cx = x0 + (x1 - x0) * frac
            out += [_at(cx, y0 - (h / 2 + 4), size), _at(cx, y0 + (h / 2 + 4), size)]
        return out
    if mode == "vertical":  # beside the short connector, so the line and its arrowhead stay visible
        (x0, y0), (_x1, y1) = points[0], points[-1]
        mid = (y0 + y1) / 2 - h / 2
        return [(_r(x0 + 8), _r(mid), w, h), (_r(x0 - 8 - w), _r(mid), w, h)]
    if mode == "elbow" and len(points) >= 3:  # in front of the target: past every channel of the gap
        (xc, yc), (xd, _yd) = points[-2], points[-1]
        lo, hi = xd + ARROW_CLEAR, xc - CORNER_CLEAR
        out.append(_at((lo + hi) / 2 if hi - lo >= w else (xc + xd) / 2, yc, size))
    if side is not None:  # an arc: on its lane when the lane is long enough, otherwise just outside it
        p, q = max((s for s in pairs if abs(s[0][1] - s[1][1]) < EPS), key=lambda s: abs(s[0][0] - s[1][0]))
        mid_x, lane = (p[0] + q[0]) / 2, p[1]
        if abs(p[0] - q[0]) >= w + 8:
            out.append((_r(mid_x - w / 2), _r(lane - h / 2), w, h))
        out.append((_r(mid_x - w / 2), _r(lane + 3 if side == "bottom" else lane - 3 - h), w, h))
    for fracs in (_COARSE, _FINE):
        spots = list(_spots(by_length, size, fracs))
        out += [_at(cx, cy, size) for cx, cy, _h in spots]  # on the line
        for spot in spots:  # next to it, when the line itself is blocked
            out += _beside(spot, size)
    for p, q in by_length:  # last resort: the middle of any segment, even one shorter than the label (it overhangs)
        out.append(_at((p[0] + q[0]) / 2, (p[1] + q[1]) / 2, size))
    return out


def edge_length(points: Sequence[Point]) -> float:
    return sum(math.hypot(q[0] - p[0], q[1] - p[1]) for p, q in zip(points, points[1:], strict=False))
