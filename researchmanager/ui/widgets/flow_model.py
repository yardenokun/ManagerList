"""Plain data describing a process diagram. Shared by the workflow designer preview and the lifecycle screens.

The flowchart widget (``flowchart.FlowchartView``) renders a ``FlowGraph``; nothing here depends on Qt or on the
database, so the designer and the runtime panel build the graph from their own data.
"""

from __future__ import annotations

from dataclasses import dataclass, field

NODE_KINDS = ("stage", "optional", "start", "end", "decision")
NODE_STATUSES = ("pending", "active", "completed", "skipped", "returned", "blocked")
EDGE_KINDS = ("advance", "skip", "branch", "rework", "reopen")


@dataclass(frozen=True)
class FlowNode:
    """One box. ``key`` is unique within the graph (the stage key). ``label`` is already Hebrew.

    ``status`` is None in the designer (a template has no run state); the runtime panel sets it so the box shows
    pending / active / completed / skipped / returned / blocked with an icon and a text, never colour alone.
    """

    key: str
    label: str
    kind: str = "stage"
    status: str | None = None
    sublabel: str = ""
    tooltip: str = ""

    def __post_init__(self) -> None:
        if self.kind not in NODE_KINDS:
            raise ValueError(f"unknown node kind {self.kind!r}")
        if self.status is not None and self.status not in NODE_STATUSES:
            raise ValueError(f"unknown node status {self.status!r}")


@dataclass(frozen=True)
class FlowEdge:
    """Arrow from ``src`` to ``dst``. ``rework`` / ``reopen`` edges normally point backwards and are drawn as loops."""

    src: str
    dst: str
    kind: str = "advance"
    label: str = ""

    def __post_init__(self) -> None:
        if self.kind not in EDGE_KINDS:
            raise ValueError(f"unknown edge kind {self.kind!r}")


@dataclass(frozen=True)
class FlowGraph:
    """Nodes in their intended reading order (the first node is where the flow starts)."""

    nodes: tuple[FlowNode, ...] = ()
    edges: tuple[FlowEdge, ...] = field(default_factory=tuple)

    def __post_init__(self) -> None:
        keys = [n.key for n in self.nodes]
        if len(keys) != len(set(keys)):
            raise ValueError("duplicate node keys")
        unknown = {e.src for e in self.edges} | {e.dst for e in self.edges}
        unknown -= set(keys)
        if unknown:
            raise ValueError(f"edges refer to unknown nodes: {sorted(unknown)}")
