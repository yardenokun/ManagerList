"""Graph builders and geometry checks shared by the flowchart tests and screen registrations (plain module)."""

from __future__ import annotations

import random

from researchmanager.ui.widgets.flow_model import FlowEdge, FlowGraph, FlowNode
from researchmanager.ui.widgets.flowchart_layout import (
    EPS,
    Layout,
    PlacedNode,
    Point,
    on_outline,
    rects_overlap,
    segment_hits_rect_interior,
)

EXPERIMENT_STAGES = [
    ("goal", "הגדרת מטרת הניסוי"),
    ("plan", "תכנון הניסוי"),
    ("approvals", "הכנות ואישורים"),
    ("calibration", "כיול ובדיקת מוכנות"),
    ("run", "ביצוע הניסוי"),
    ("analysis", "עיבוד וניתוח נתונים"),
    ("verify", "אימות ובקרת תוצאות"),
    ("report", "סיכום ותיעוד"),
]


def experiment_graph(statuses: dict[str, str] | None = None) -> FlowGraph:
    """The built-in eight-stage experiment workflow: one optional stage, a skip edge, rework and reopen loops."""
    statuses = statuses or {}
    nodes = []
    for key, label in EXPERIMENT_STAGES:
        kind = "optional" if key == "calibration" else "stage"
        nodes.append(FlowNode(key, label, kind, statuses.get(key)))
    edges = [FlowEdge(a[0], b[0]) for a, b in zip(EXPERIMENT_STAGES, EXPERIMENT_STAGES[1:], strict=False)]
    edges.append(FlowEdge("approvals", "run", "skip", "ללא כיול"))
    edges.append(FlowEdge("verify", "analysis", "rework", "נדרש תיקון"))
    edges.append(FlowEdge("verify", "plan", "rework", "תכנון מחדש"))
    edges.append(FlowEdge("report", "verify", "reopen", "פתיחה מחדש"))
    return FlowGraph(tuple(nodes), tuple(edges))


def lifecycle_graph(statuses: dict[str, str] | None = None) -> FlowGraph:
    """Lifecycle-like process with start/end, decisions (go / no-go, approve / reject), a hold branch and loops."""
    statuses = statuses or {}

    def node(key, label, kind="stage", sub=""):
        return FlowNode(key, label, kind, statuses.get(key), sub)

    nodes = (
        node("start", "פתיחת פרויקט", "start"),
        node("discover", "גילוי ותיאום פנימי"),
        node("market", "חקר שוק וסינון ספקים", "optional"),
        node("tender", "מכרז ובחירת ספק", "optional"),
        node("trials", "ניסויים ואימות"),
        node("gate", "החלטת המשך", "decision"),
        node("legal", "התקשרות והסדרה משפטית"),
        node("hold", "בהמתנה"),
        node("execute", "ביצוע, מעקב ובקרה"),
        node("launch", "השקה, העברה וסגירה"),
        node("end", "סגירת פרויקט", "end"),
    )
    edges = (
        FlowEdge("start", "discover"),
        FlowEdge("discover", "market"),
        FlowEdge("market", "tender"),
        FlowEdge("tender", "trials"),
        FlowEdge("trials", "gate"),
        FlowEdge("gate", "legal", "branch", "אושר"),
        FlowEdge("gate", "hold", "branch", "הושהה"),
        FlowEdge("legal", "execute"),
        FlowEdge("hold", "execute"),
        FlowEdge("execute", "launch"),
        FlowEdge("launch", "end"),
        FlowEdge("discover", "trials", "skip", "ללא ספק"),
        FlowEdge("gate", "trials", "rework", "נדרש ניסוי נוסף"),
        FlowEdge("launch", "execute", "rework", "תיקון לפני סגירה"),
        FlowEdge("end", "launch", "reopen", "פתיחה מחדש"),
    )
    return FlowGraph(nodes, edges)


def chain(n: int, prefix: str = "n") -> FlowGraph:
    nodes = tuple(FlowNode(f"{prefix}{i}", f"שלב {i + 1}") for i in range(n))
    edges = tuple(FlowEdge(f"{prefix}{i}", f"{prefix}{i + 1}") for i in range(n - 1))
    return FlowGraph(nodes, edges)


def decision_fan_graph(labelled: bool = True) -> FlowGraph:
    """Approve / reject / need-more-information: a three-way decision that rejoins, with a rework loop back."""

    def branch(dst: str, label: str) -> FlowEdge:
        return FlowEdge("d", dst, "branch", label if labelled else "")

    nodes = (
        FlowNode("s", "הגשת בקשה", "start"),
        FlowNode("rev", "בדיקת הבקשה"),
        FlowNode("d", "האם הבקשה אושרה?", "decision"),
        FlowNode("ap", "אישור סופי"),
        FlowNode("rj", "דחייה ותיעוד"),
        FlowNode("hold", "המתנה למידע נוסף"),
        FlowNode("e", "סגירה", "end"),
    )
    edges = (
        FlowEdge("s", "rev"),
        FlowEdge("rev", "d"),
        branch("ap", "אושר"),
        branch("rj", "נדחה"),
        branch("hold", "נדרש מידע"),
        FlowEdge("ap", "e"),
        FlowEdge("rj", "e"),
        FlowEdge("hold", "rev", "rework", "הושלם המידע" if labelled else ""),
    )
    return FlowGraph(nodes, edges)


def big_graph(nodes: int = 60, edges: int = 90, seed: int = 7) -> FlowGraph:
    """Deterministic large graph: a spine, branches that rejoin, skip edges and loops (about *edges* edges in total)."""
    rng = random.Random(seed)
    kinds = ["stage", "optional", "decision"]
    flow_nodes = [FlowNode("n0", "התחלה", "start")]
    for i in range(1, nodes - 1):
        kind = rng.choice(kinds) if i % 5 else "stage"
        flow_nodes.append(FlowNode(f"n{i}", f"שלב מספר {i}", kind))
    flow_nodes.append(FlowNode(f"n{nodes - 1}", "סיום", "end"))
    pairs: dict[tuple[int, int], str] = {(i, i + 1): "advance" for i in range(nodes - 1)}
    while len(pairs) < edges:
        a = rng.randrange(0, nodes)
        if rng.random() < 0.4:
            b = rng.randrange(0, a + 1) if a else 0
            kind = rng.choice(["rework", "reopen"])
        else:
            b = min(nodes - 1, a + rng.randrange(2, 7))
            kind = rng.choice(["skip", "branch"])
        if (a, b) not in pairs and a != b:
            pairs[(a, b)] = kind
    flow_edges = tuple(FlowEdge(f"n{a}", f"n{b}", k) for (a, b), k in sorted(pairs.items()))
    return FlowGraph(tuple(flow_nodes), flow_edges)


def random_graph(seed: int, max_nodes: int = 14) -> FlowGraph:
    """Small random graph mixing every node and edge kind, self loops and parallel edges; for invariant sweeps."""
    rng = random.Random(seed)
    n = rng.randrange(1, max_nodes + 1)
    kinds = ("stage", "optional", "start", "end", "decision")
    nodes = tuple(FlowNode(f"k{i}", "תווית " * rng.randrange(1, 4), rng.choice(kinds)) for i in range(n))
    edge_kinds = ("advance", "skip", "branch", "rework", "reopen")
    edges = []
    for _ in range(rng.randrange(0, 2 * n + 1)):
        a, b = rng.randrange(n), rng.randrange(n)
        label = rng.choice(["", "", "כן", "לא", "נדרש תיקון"])
        edges.append(FlowEdge(f"k{a}", f"k{b}", rng.choice(edge_kinds), label))
    return FlowGraph(nodes, tuple(edges))


# ---------------------------------------------------------------------------------------------- geometry checks


def _inside_diamond(node: PlacedNode, p: Point, tol: float = 2e-3) -> bool:
    return abs(p[0] - node.cx) / (node.w / 2) + abs(p[1] - node.cy) / (node.h / 2) < 1 - tol


def _segment_hits_diamond(node: PlacedNode, p: Point, q: Point) -> bool:
    hw, hh = node.w / 2, node.h / 2
    if abs(p[1] - q[1]) < EPS:  # horizontal: closest approach to the centre column
        x = min(max(node.cx, min(p[0], q[0])), max(p[0], q[0]))
        return abs(x - node.cx) / hw + abs(p[1] - node.cy) / hh < 1 - 2e-3
    y = min(max(node.cy, min(p[1], q[1])), max(p[1], q[1]))
    return abs(p[0] - node.cx) / hw + abs(y - node.cy) / hh < 1 - 2e-3


def segment_crosses_node(node: PlacedNode, p: Point, q: Point) -> bool:
    if node.kind == "decision":
        return _segment_hits_diamond(node, p, q)
    return segment_hits_rect_interior(p, q, node.rect, shrink=0.5)


def layout_violations(layout: Layout) -> list[str]:
    """Every geometric rule the diagram must obey; an empty list means the layout is clean."""
    bad: list[str] = []
    nodes = list(layout.nodes.values())
    bx, by, bw, bh = layout.bounds
    for i, a in enumerate(nodes):
        if a.x < bx - EPS or a.y < by - EPS or a.right > bx + bw + EPS or a.bottom > by + bh + EPS:
            bad.append(f"node {a.key} outside bounds")
        for b in nodes[i + 1 :]:
            if rects_overlap(a.rect, b.rect):
                bad.append(f"nodes {a.key} and {b.key} overlap")
    for e in layout.edges:
        s, d = layout.nodes[e.src], layout.nodes[e.dst]
        if len(e.points) < 2:
            bad.append(f"edge {e.index} has fewer than two points")
            continue
        if not on_outline(s, e.points[0]):
            bad.append(f"edge {e.index} does not start on {e.src}")
        if not on_outline(d, e.points[-1]):
            bad.append(f"edge {e.index} does not end on {e.dst}")
        for p, q in zip(e.points, e.points[1:], strict=False):
            if abs(p[0] - q[0]) > EPS and abs(p[1] - q[1]) > EPS:
                bad.append(f"edge {e.index} has a diagonal segment")
            bad += [f"edge {e.index} crosses node {n.key}" for n in nodes if segment_crosses_node(n, p, q)]
        if e.label_rect is not None:
            bad += [
                f"label of edge {e.index} covers node {n.key}" for n in nodes if rects_overlap(e.label_rect, n.rect)
            ]
    return bad


def lane_conflicts(layout: Layout) -> list[str]:
    """Two arcs (top/bottom ports) on the same side and level must not share a column: parallel loops get distinct radii."""
    bad = []
    arcs = [e for e in layout.edges if e.mode == "arc"]
    for i, a in enumerate(arcs):
        for b in arcs[i + 1 :]:
            if a.side != b.side or a.lane != b.lane:
                continue
            ra = sorted(layout.nodes[k].layer for k in (a.src, a.dst))
            rb = sorted(layout.nodes[k].layer for k in (b.src, b.dst))
            if not (ra[1] < rb[0] or rb[1] < ra[0]):
                bad.append(f"arcs {a.index} and {b.index} share lane {a.side}/{a.lane}")
    return bad


def _horizontal(p: Point, q: Point) -> bool:
    return abs(p[1] - q[1]) < EPS


def _same_line_overlap(p: Point, q: Point, a: Point, b: Point) -> bool:
    """Two collinear segments that share a stretch (connectors that run on one trunk)."""
    if _horizontal(p, q) and _horizontal(a, b) and abs(p[1] - a[1]) < EPS:
        return max(min(p[0], q[0]), min(a[0], b[0])) < min(max(p[0], q[0]), max(a[0], b[0]))
    if not _horizontal(p, q) and not _horizontal(a, b) and abs(p[0] - a[0]) < EPS:
        return max(min(p[1], q[1]), min(a[1], b[1])) < min(max(p[1], q[1]), max(a[1], b[1]))
    return False


def _crosses(p: Point, q: Point, a: Point, b: Point) -> bool:
    """A horizontal and a vertical segment that cross strictly inside both."""
    if _horizontal(p, q) == _horizontal(a, b):
        return False
    h, v = ((p, q), (a, b)) if _horizontal(p, q) else ((a, b), (p, q))
    x, y = v[0][0], h[0][1]
    return (
        min(h[0][0], h[1][0]) + EPS < x < max(h[0][0], h[1][0]) - EPS
        and min(v[0][1], v[1][1]) + EPS < y < max(v[0][1], v[1][1]) - EPS
    )


def edge_crossings(layout: Layout) -> int:
    """Number of places where two different connectors cross (shared trunks and touching ends do not count)."""
    total = 0
    for i, a in enumerate(layout.edges):
        for b in layout.edges[i + 1 :]:
            for p, q in zip(a.points, a.points[1:], strict=False):
                total += sum(1 for r, s in zip(b.points, b.points[1:], strict=False) if _crosses(p, q, r, s))
    return total


def labels_on_foreign_connectors(layout: Layout) -> list[tuple[int, int]]:
    """(edge whose label hides, edge that is hidden) pairs: a label lying over a connector that is not its own."""
    bad: set[tuple[int, int]] = set()
    for edge in layout.edges:
        if edge.label_rect is None:
            continue
        own = list(zip(edge.points, edge.points[1:], strict=False))
        for other in layout.edges:
            if other.index == edge.index:
                continue
            for p, q in zip(other.points, other.points[1:], strict=False):
                if segment_hits_rect_interior(p, q, edge.label_rect, shrink=0.5) and not any(
                    _same_line_overlap(p, q, a, b) for a, b in own
                ):
                    bad.add((edge.index, other.index))
    return sorted(bad)
