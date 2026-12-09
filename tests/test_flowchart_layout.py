"""Geometry of the process-diagram layout (pure, no Qt): invariants hold on named, random and large graphs."""

from __future__ import annotations

import time

import pytest
from helpers_flowchart import (
    big_graph,
    chain,
    decision_fan_graph,
    edge_crossings,
    experiment_graph,
    labels_on_foreign_connectors,
    lane_conflicts,
    layout_violations,
    lifecycle_graph,
    random_graph,
    segment_crosses_node,
)

from researchmanager.ui.widgets.flow_model import FlowEdge, FlowGraph, FlowNode
from researchmanager.ui.widgets import flowchart_layout as fl
from researchmanager.ui.widgets.flowchart_layout import (
    Metrics,
    PlacedNode,
    border_point,
    compute_layout,
    edge_length,
    on_outline,
    port_offsets,
    rect_union,
    rects_overlap,
    segment_hits_rect_interior,
)

M = Metrics(node_w=150, node_h=64)


def labels(graph: FlowGraph, width: float = 60.0) -> dict[int, tuple[float, float]]:
    return {i: (width, 22.0) for i, e in enumerate(graph.edges) if e.label}


def lay(graph: FlowGraph, metrics: Metrics = M, width: float = 60.0):
    return compute_layout(graph, metrics, labels(graph, width))


def nodes(*specs: tuple[str, str]) -> tuple[FlowNode, ...]:
    return tuple(FlowNode(key, key, kind) for key, kind in specs)


def stages(*keys: str) -> tuple[FlowNode, ...]:
    return nodes(*[(k, "stage") for k in keys])


def edge_of(layout, src: str, dst: str, kind: str | None = None):
    return next(e for e in layout.edges if e.src == src and e.dst == dst and (kind is None or e.kind == kind))


# ------------------------------------------------------------------------------------------------ invariants


@pytest.mark.parametrize(
    "graph", [experiment_graph(), lifecycle_graph(), chain(1), chain(2), chain(12), big_graph()],
    ids=["experiment", "lifecycle", "one", "two", "twelve", "big-60-90"],
)
def test_named_graphs_have_no_violations(graph):
    layout = lay(graph)
    assert layout_violations(layout) == []
    assert lane_conflicts(layout) == []


@pytest.mark.parametrize("seed", range(250))
def test_random_graphs_have_no_violations(seed):
    graph = random_graph(seed, max_nodes=16)
    metrics = Metrics(node_w=130 + seed % 3 * 24, node_h=48 + seed % 4 * 10)
    layout = compute_layout(graph, metrics, {i: (40 + (i * 31 + seed) % 110, 22.0) for i, e in enumerate(graph.edges) if e.label})
    assert layout_violations(layout) == []
    assert lane_conflicts(layout) == []


def test_empty_graph():
    layout = compute_layout(FlowGraph(), M)
    assert layout.nodes == {} and layout.edges == () and layout.bounds == (0.0, 0.0, 0.0, 0.0)


def test_single_node_fills_bounds_with_margin():
    layout = lay(FlowGraph(stages("a")))
    node = layout.nodes["a"]
    assert (node.x, node.y) == (M.margin, M.margin)
    assert layout.bounds == (0.0, 0.0, 150 + 2 * M.margin, 64 + 2 * M.margin)


def test_everything_lies_inside_the_bounds_which_start_at_zero():
    layout = lay(experiment_graph())
    x0, y0, w, h = layout.bounds
    assert (x0, y0) == (0.0, 0.0)
    for e in layout.edges:
        for px, py in e.points:
            assert 0 <= px <= w and 0 <= py <= h
        if e.label_rect:
            lx, ly, lw, lh = e.label_rect
            assert lx >= 0 and ly >= 0 and lx + lw <= w and ly + lh <= h


# ------------------------------------------------------------------------------------------------ reading order


def test_flow_reads_right_to_left_with_the_first_node_at_the_right():
    layout = lay(chain(6))
    xs = [layout.nodes[f"n{i}"].x for i in range(6)]
    assert xs == sorted(xs, reverse=True) and len(set(xs)) == 6
    assert max(n.right for n in layout.nodes.values()) == layout.nodes["n0"].right
    assert {n.row for n in layout.nodes.values()} == {0}


def test_forward_edges_run_leftwards_and_end_with_the_arrow_on_the_target():
    layout = lay(chain(3))
    for e in layout.edges:
        (x0, y0), (x1, y1) = e.points[0], e.points[-1]
        assert x1 < x0 and y0 == y1 and e.mode == "straight" and not e.backward


def test_edge_less_graph_is_one_row_in_list_order():
    layout = lay(FlowGraph(stages("a", "b", "c", "d")))
    assert [layout.nodes[k].layer for k in "abcd"] == [0, 1, 2, 3]
    assert {layout.nodes[k].row for k in "abcd"} == {0}
    assert layout.edges == ()


def test_isolated_node_continues_the_reading_order_after_a_chain():
    graph = FlowGraph(stages("a", "b", "x"), (FlowEdge("a", "b"),))
    layout = lay(graph)
    assert layout.nodes["x"].layer == layout.nodes["b"].layer + 1 and layout.nodes["x"].row == 0


def test_layers_follow_the_longest_forward_path():
    graph = FlowGraph(stages("a", "b", "c", "d"), (FlowEdge("a", "b"), FlowEdge("b", "c"), FlowEdge("a", "c", "skip"), FlowEdge("c", "d")))
    layout = lay(graph)
    assert [layout.nodes[k].layer for k in "abcd"] == [0, 1, 2, 3]


# ------------------------------------------------------------------------------------------------ branches


def test_branches_fan_out_downwards_and_the_first_child_keeps_the_row():
    graph = FlowGraph(
        nodes(("d", "decision"), ("x", "stage"), ("y", "stage"), ("z", "stage")),
        (FlowEdge("d", "x", "branch"), FlowEdge("d", "y", "branch"), FlowEdge("d", "z", "branch")),
    )
    layout = lay(graph)
    assert [layout.nodes[k].layer for k in "xyz"] == [1, 1, 1]
    assert [layout.nodes[k].row for k in "xyz"] == [0, 1, 2]
    assert layout.nodes["d"].row == 0
    assert layout_violations(layout) == []


def test_advance_edge_wins_the_parent_row_over_a_branch():
    graph = FlowGraph(
        stages("p", "hold", "next"),
        (FlowEdge("p", "hold", "branch"), FlowEdge("p", "next", "advance")),
    )
    layout = lay(graph)
    assert layout.nodes["next"].row == 0 and layout.nodes["hold"].row == 1


def test_join_returns_to_the_topmost_parent_row():
    graph = FlowGraph(
        nodes(("a", "stage"), ("b", "stage"), ("c", "stage"), ("j", "stage")),
        (FlowEdge("a", "b"), FlowEdge("a", "c", "branch"), FlowEdge("b", "j"), FlowEdge("c", "j")),
    )
    layout = lay(graph)
    assert layout.nodes["c"].row == 1 and layout.nodes["j"].row == 0
    assert edge_of(layout, "c", "j").mode == "elbow"
    assert layout_violations(layout) == []


def test_branch_chain_stays_on_its_row_until_it_joins():
    graph = FlowGraph(
        stages("a", "b", "c", "h1", "h2", "j"),
        (
            FlowEdge("a", "b"), FlowEdge("b", "c"), FlowEdge("a", "h1", "branch"), FlowEdge("h1", "h2"),
            FlowEdge("c", "j"), FlowEdge("h2", "j"),
        ),
    )
    layout = lay(graph)
    assert layout.nodes["h1"].row == layout.nodes["h2"].row == 1
    assert layout_violations(layout) == []


# ------------------------------------------------------------------------------------------------ loops and skips


def test_rework_loops_run_below_and_skip_arcs_above_without_touching_nodes():
    layout = lay(experiment_graph())
    skip = edge_of(layout, "approvals", "run", "skip")
    assert skip.mode == "arc" and skip.side == "top" and not skip.backward
    for src, dst in (("verify", "analysis"), ("verify", "plan"), ("report", "verify")):
        e = edge_of(layout, src, dst)
        assert e.mode == "arc" and e.side == "bottom" and e.backward
    assert layout_violations(layout) == []


def test_loop_endpoints_leave_and_enter_through_the_bottom_border_and_arrive_pointing_up():
    layout = lay(experiment_graph())
    e = edge_of(layout, "verify", "analysis")
    src, dst = layout.nodes["verify"], layout.nodes["analysis"]
    assert e.points[0][1] == src.bottom and e.points[-1][1] == dst.bottom
    assert e.points[-2][1] > e.points[-1][1]  # last segment points up into the node
    skip = edge_of(layout, "approvals", "run", "skip")
    assert skip.points[-2][1] < skip.points[-1][1]  # skip arc comes down onto the target


def test_parallel_loops_get_distinct_radii_and_ports():
    graph = FlowGraph(
        stages("a", "b", "c", "d", "e"),
        (
            FlowEdge("a", "b"), FlowEdge("b", "c"), FlowEdge("c", "d"), FlowEdge("d", "e"),
            FlowEdge("e", "d", "rework", "x"), FlowEdge("e", "c", "rework", "y"), FlowEdge("e", "a", "reopen", "z"),
            FlowEdge("d", "b", "rework", "w"),
        ),
    )
    layout = lay(graph)
    loops = [e for e in layout.edges if e.backward]
    lane_ys = {e.index: e.points[1][1] for e in loops}
    assert len(set(lane_ys.values())) >= 3  # overlapping loops never share a lane height
    assert lane_conflicts(layout) == []
    starts = [e.points[0] for e in loops if e.src == "e"]
    assert len({p[0] for p in starts}) == 3  # three loops leave node e on three different ports
    assert layout_violations(layout) == []
    nested = edge_of(layout, "e", "d"), edge_of(layout, "e", "c"), edge_of(layout, "e", "a")
    assert nested[0].points[1][1] < nested[1].points[1][1] < nested[2].points[1][1]  # longer loops sit further out


def test_loops_over_disjoint_stretches_may_share_a_lane():
    graph = FlowGraph(
        stages("a", "b", "c", "d", "e", "f"),
        (
            FlowEdge("a", "b"), FlowEdge("b", "c"), FlowEdge("c", "d"), FlowEdge("d", "e"), FlowEdge("e", "f"),
            FlowEdge("b", "a", "rework"), FlowEdge("f", "e", "rework"),
        ),
    )
    layout = lay(graph)
    assert edge_of(layout, "b", "a").lane == edge_of(layout, "f", "e").lane == 0


def test_lane_stays_close_to_the_loop_it_belongs_to():
    graph = FlowGraph(
        stages("a", "b", "c", "x", "y"),
        (FlowEdge("a", "b"), FlowEdge("b", "c"), FlowEdge("a", "x", "branch"), FlowEdge("x", "y"), FlowEdge("c", "b", "rework")),
    )
    layout = lay(graph)
    loop = edge_of(layout, "c", "b")
    # the branch row below does not push the lane of a loop between two top-row nodes far away
    assert loop.side == "top" or loop.points[1][1] < layout.nodes["x"].bottom + 80
    assert layout_violations(layout) == []


def test_self_loop_is_a_small_arc_on_the_node():
    graph = FlowGraph(stages("a", "b"), (FlowEdge("a", "b"), FlowEdge("b", "b", "rework", "x")))
    layout = lay(graph)
    loop = edge_of(layout, "b", "b")
    node = layout.nodes["b"]
    assert loop.backward and loop.mode == "arc" and loop.points[0][0] != loop.points[-1][0]
    assert all(node.x < p[0] < node.right for p in (loop.points[0], loop.points[-1]))
    assert layout_violations(layout) == []


def test_backward_edge_between_siblings_in_a_column_is_a_straight_vertical_connector():
    graph = FlowGraph(
        stages("a", "x", "y"), (FlowEdge("a", "x", "branch"), FlowEdge("a", "y", "branch"), FlowEdge("y", "x", "rework", "back")),
    )
    layout = lay(graph)
    e = edge_of(layout, "y", "x")
    assert e.mode == "vertical" and e.backward and len(e.points) == 2 and e.points[0][0] == e.points[1][0]
    assert e.points[0][1] > e.points[1][1]  # runs upwards
    assert layout_violations(layout) == []


def test_non_adjacent_siblings_connect_through_the_gap_beside_the_column():
    graph = FlowGraph(
        stages("a", "x", "y", "z"),
        (FlowEdge("a", "x", "branch"), FlowEdge("a", "y", "branch"), FlowEdge("a", "z", "branch"), FlowEdge("z", "x", "rework", "back")),
    )
    layout = lay(graph)
    e = edge_of(layout, "z", "x")
    assert e.mode == "gap" and layout_violations(layout) == []
    assert layout.nodes["y"].row == 1 and not any(segment_crosses_node(layout.nodes["y"], p, q) for p, q in zip(e.points, e.points[1:], strict=False))


def test_nodes_covered_on_both_sides_leave_through_the_gap_beside_them():
    graph = FlowGraph(
        stages("a", "x", "y", "z", "b", "c"),
        (
            FlowEdge("a", "x", "branch"), FlowEdge("a", "y", "branch"), FlowEdge("a", "z", "branch"),
            FlowEdge("y", "b", "rework", "back"), FlowEdge("b", "c"), FlowEdge("y", "c", "skip", "over"), FlowEdge("y", "y", "rework"),
        ),
    )
    layout = lay(graph)
    assert layout.nodes["y"].row == 1
    modes = {e.kind + str(e.index): e.mode for e in layout.edges if e.src == "y"}
    assert "gap_arc" in modes.values()
    assert layout_violations(layout) == []


# ------------------------------------------------------------------------------------------------ endpoints and shapes


@pytest.mark.parametrize("kind", ["stage", "optional", "start", "end", "decision"])
def test_every_edge_touches_the_outline_of_every_node_kind(kind):
    graph = FlowGraph(
        nodes(("a", kind), ("b", kind), ("c", kind)),
        (
            FlowEdge("a", "b"), FlowEdge("b", "c"), FlowEdge("a", "c", "skip"), FlowEdge("c", "a", "rework"),
            FlowEdge("c", "b", "reopen"), FlowEdge("b", "b", "rework"),
        ),
    )
    layout = lay(graph)
    assert layout_violations(layout) == []
    for e in layout.edges:
        assert on_outline(layout.nodes[e.src], e.points[0]) and on_outline(layout.nodes[e.dst], e.points[-1])


def test_border_points_and_outline_check():
    rect = PlacedNode("r", "stage", 0, 0, 0, 10.0, 20.0, 100.0, 40.0)
    diamond = PlacedNode("d", "decision", 0, 0, 0, 10.0, 20.0, 100.0, 40.0)
    assert border_point(rect, "L") == (10.0, 40.0) and border_point(rect, "R") == (110.0, 40.0)
    assert border_point(rect, "T", 5) == (65.0, 20.0) and border_point(rect, "B", -5) == (55.0, 60.0)
    assert border_point(diamond, "L") == (10.0, 40.0) and border_point(diamond, "T") == (60.0, 20.0)
    px, py = border_point(diamond, "B", 10)
    assert on_outline(diamond, (px, py)) and py < 60.0  # inside the bounding box, on the diamond edge
    assert on_outline(rect, (60.0, 20.0)) and not on_outline(rect, (60.0, 30.0))
    assert not on_outline(diamond, (10.0, 20.0))  # the box corner is not on the diamond


def test_port_offsets_are_centred_and_squeezed_to_the_straight_part():
    node = PlacedNode("n", "stage", 0, 0, 0, 0.0, 0.0, 100.0, 40.0)
    assert port_offsets(node, 0, 18, 10) == [] and port_offsets(node, 1, 18, 10) == [0.0]
    assert port_offsets(node, 3, 18, 10) == [-18.0, 0.0, 18.0]
    squeezed = port_offsets(node, 9, 18, 10)
    assert max(squeezed) <= 100 / 2 - 10 and squeezed == sorted(squeezed)
    pill = PlacedNode("p", "start", 0, 0, 0, 0.0, 0.0, 100.0, 40.0)
    assert max(port_offsets(pill, 9, 18, 10)) <= 100 / 2 - 20  # pills have rounder ends


def test_geometry_helpers():
    assert rects_overlap((0, 0, 10, 10), (5, 5, 10, 10)) and not rects_overlap((0, 0, 10, 10), (10, 0, 10, 10))
    assert rects_overlap((0, 0, 10, 10), (11, 0, 10, 10), pad=1.0)
    assert rect_union([(0, 0, 5, 5), (10, 10, 5, 5)]) == (0, 0, 15, 15)
    box = (10.0, 10.0, 20.0, 20.0)
    assert segment_hits_rect_interior((0, 20), (40, 20), box)
    assert not segment_hits_rect_interior((0, 10), (40, 10), box)  # runs along the border
    assert not segment_hits_rect_interior((0, 5), (40, 5), box)
    assert edge_length(((0.0, 0.0), (3.0, 0.0), (3.0, 4.0))) == 7.0


# ------------------------------------------------------------------------------------------------ labels and gaps


def test_gaps_grow_to_hold_the_label_of_the_connector_in_them():
    graph = FlowGraph(stages("a", "b"), (FlowEdge("a", "b", "branch", "תווית ארוכה מאוד"),))
    narrow, wide = lay(graph, width=30), lay(graph, width=200)
    gap = lambda layout: layout.nodes["a"].x - layout.nodes["b"].right  # noqa: E731
    assert gap(narrow) == M.gap_min and gap(wide) >= 200 + 2 * M.label_pad
    label = wide.edges[0].label_rect
    assert label is not None and not rects_overlap(label, wide.nodes["a"].rect) and not rects_overlap(label, wide.nodes["b"].rect)


def test_labels_never_cover_nodes_or_each_other_in_the_lifecycle_graph():
    layout = lay(lifecycle_graph(), width=90)
    rects = [e.label_rect for e in layout.edges if e.label_rect]
    assert len(rects) == sum(1 for e in lifecycle_graph().edges if e.label)
    for i, a in enumerate(rects):
        assert not any(rects_overlap(a, n.rect) for n in layout.nodes.values())
        assert not any(rects_overlap(a, b) for b in rects[i + 1 :])


def test_label_wider_than_a_self_loop_is_placed_outside_it():
    graph = FlowGraph(stages("a"), (FlowEdge("a", "a", "rework", "תווית רחבה מאוד"),))
    layout = lay(graph, width=120)
    label = layout.edges[0].label_rect
    assert label is not None and label[1] >= layout.nodes["a"].bottom
    assert layout_violations(layout) == []


def test_label_beside_a_vertical_connector_leaves_the_line_visible():
    graph = FlowGraph(
        stages("a", "x", "y"), (FlowEdge("a", "x", "branch"), FlowEdge("a", "y", "branch"), FlowEdge("y", "x", "rework", "back")),
    )
    layout = lay(graph)
    e = edge_of(layout, "y", "x")
    lx = e.label_rect[0]
    assert lx > e.points[0][0] or lx + e.label_rect[2] < e.points[0][0]


# ------------------------------------------------------------------------------------------------ determinism and speed


@pytest.mark.parametrize("graph", [experiment_graph(), lifecycle_graph(), big_graph(), random_graph(11), random_graph(99)])
def test_same_graph_gives_identical_geometry(graph):
    rebuilt = FlowGraph(tuple(graph.nodes), tuple(graph.edges))
    assert lay(graph) == lay(rebuilt) == lay(graph)


def test_layout_of_sixty_nodes_and_ninety_edges_is_fast():
    graph = big_graph(60, 90)
    assert len(graph.nodes) == 60 and len(graph.edges) == 90
    start = time.perf_counter()
    layout = lay(graph)
    assert time.perf_counter() - start < 0.5
    assert len(layout.nodes) == 60 and len(layout.edges) == 90


def test_layout_is_independent_of_the_edge_label_dictionary_when_there_are_no_labels():
    graph = chain(5)
    assert compute_layout(graph, M) == compute_layout(graph, M, {})


# ------------------------------------------------------------------------------------------------ channels and labels


def request(group, lo, hi, *runs):
    return fl._Request(group, lo, hi, tuple(runs))


def test_crossings_count_runs_that_pass_the_other_channel():
    tall = request("tall", 0, 100, (50, "L"))
    short = request("short", 10, 30, (20, "R"))
    # tall nearer the right boundary: its leftward run at y=50 is outside short's span, short's run at y=20 from the
    # right passes tall's channel inside its span
    assert fl._crossings(tall, short) == 1
    assert fl._crossings(short, tall) == 0  # short nearer the right: its run stays right of tall, tall's lies outside
    clean_a, clean_b = request("a", 0, 10, (5, "R")), request("b", 20, 30, (25, "L"))
    assert fl._crossings(clean_a, clean_b) == 0 == fl._crossings(clean_b, clean_a)
    assert fl._crossings(request("x", 0, 10, (10, "R")), request("y", 0, 10, (0, "L"))) == 0  # ends touch, no cross


def test_order_columns_puts_the_column_that_would_be_crossed_on_the_far_side():
    a = [request("a", 0, 100, (0, "R"), (100, "L"))]
    b = [request("b", 40, 60, (40, "R"), (60, "L"))]
    ordered = fl._order_columns([a, b])
    assert sorted(g[0].group for g in ordered) == ["a", "b"]
    cost = sum(fl._column_cost(ordered[i], ordered[j]) for i in range(2) for j in range(i + 1, 2))
    assert cost == min(fl._column_cost(a, b), fl._column_cost(b, a))


def test_order_columns_is_stable_when_nothing_crosses_and_skips_huge_gaps():
    columns = [[request(i, i * 10, i * 10 + 5, (i * 10 + 2, "R"))] for i in range(6)]
    assert fl._order_columns(columns) == columns
    huge = [[request(i, 0, 100, (i, "R"))] for i in range(fl._ORDER_LIMIT + 1)]
    assert fl._order_columns(huge) is huge
    assert fl._order_columns([]) == [] and fl._order_columns(columns[:1]) == columns[:1]


@pytest.mark.parametrize("labelled", [True, False], ids=["labelled", "plain"])
def test_a_decision_fan_has_no_crossings_and_no_label_on_a_foreign_connector(labelled):
    layout = lay(decision_fan_graph(labelled))
    assert layout_violations(layout) == []
    assert edge_crossings(layout) == 0
    assert labels_on_foreign_connectors(layout) == []


@pytest.mark.parametrize("graph", [experiment_graph(), lifecycle_graph()], ids=["experiment", "lifecycle"])
def test_the_shipped_example_diagrams_are_free_of_crossings_and_label_conflicts(graph):
    layout = lay(graph)
    assert edge_crossings(layout) == 0 and labels_on_foreign_connectors(layout) == []


def test_each_label_of_a_fan_hugs_its_own_connector_between_source_and_target():
    layout = lay(decision_fan_graph())
    source = layout.nodes["d"]
    for target in ("ap", "rj", "hold"):
        e = edge_of(layout, "d", target)
        assert e.label_rect is not None
        lx, _ly, lw, _lh = e.label_rect
        dst = layout.nodes[target]
        assert not rects_overlap(e.label_rect, dst.rect) and not rects_overlap(e.label_rect, source.rect)
        assert dst.right - 1 <= lx and lx + lw <= source.x + 1, f"label of d->{target} lies outside the gap"
        near = any(
            segment_hits_rect_interior(p, q, e.label_rect, shrink=-8.0) for p, q in zip(e.points, e.points[1:], strict=False)
        )
        assert near, f"the label of d->{target} is more than 8 px away from its own connector"


def test_a_crossing_counter_sees_a_crossing_and_ignores_touching_ends():
    from helpers_flowchart import _crosses

    assert _crosses((0, 5), (10, 5), (5, 0), (5, 10))
    assert not _crosses((0, 5), (10, 5), (10, 0), (10, 10))  # touches at an end
    assert not _crosses((0, 5), (10, 5), (0, 9), (10, 9))  # parallel


def test_random_diagrams_rarely_hide_a_connector_under_a_label():
    """Dense random graphs (self loops, parallel edges, every kind) may force a label onto a connector; keep it rare."""
    conflicted = sum(1 for seed in range(300) if labels_on_foreign_connectors(lay(random_graph(seed))))
    assert conflicted <= 75, f"{conflicted} of 300 random diagrams have a label over a foreign connector"


def test_crossings_stay_low_on_random_diagrams():
    total = sum(edge_crossings(lay(random_graph(seed))) for seed in range(300))
    assert total <= 2000, f"{total} connector crossings over 300 random diagrams"


def test_label_placement_takes_the_cheapest_spot_when_every_spot_conflicts():
    """Two nodes side by side and a label far larger than the gap: it must still be placed, over the cheapest spot."""
    graph = FlowGraph(stages("a", "b"), (FlowEdge("a", "b", "advance", "תווית ארוכה מאוד מאוד"),))
    layout = compute_layout(graph, M, {0: (900.0, 40.0)})
    assert layout.edges[0].label_rect is not None


def test_labelling_hundreds_of_edges_is_fast():
    base = big_graph(300, 450)
    graph = FlowGraph(
        base.nodes, tuple(FlowEdge(e.src, e.dst, e.kind, "כן" if i % 2 else "") for i, e in enumerate(base.edges))
    )
    start = time.perf_counter()
    layout = lay(graph)
    assert time.perf_counter() - start < 10
    assert sum(1 for e in layout.edges if e.label_rect is not None) == sum(1 for e in graph.edges if e.label)
