"""Screen registrations for the flowchart widget (merged into tests/screens.py)."""

from __future__ import annotations

from helpers_flowchart import decision_fan_graph, experiment_graph, lifecycle_graph
from screen_env import ScreenEnv, open_session  # noqa: F401

from researchmanager.ui.widgets.flow_model import FlowGraph
from researchmanager.ui.widgets.flowchart import FlowchartView

EXPERIMENT_STATUS = {
    "goal": "completed", "plan": "completed", "approvals": "completed", "calibration": "skipped", "run": "active",
    "analysis": "pending", "verify": "pending", "report": "pending",
}
LIFECYCLE_STATUS = {
    "start": "completed", "discover": "completed", "market": "skipped", "tender": "returned", "trials": "active",
    "gate": "blocked", "legal": "pending", "hold": "pending", "execute": "pending", "launch": "pending", "end": "pending",
}


def _view(graph: FlowGraph, selected: str | None = None) -> FlowchartView:
    view = FlowchartView()
    view.set_graph(graph)
    if selected:
        view.select_node(selected)
    return view


def experiment(env):
    """Designer preview: eight stages, one optional, a skip edge, two rework loops and a reopen loop."""
    return _view(experiment_graph())


def experiment_running(env):
    """Run-status view of the same process: every status with its icon and text, one node selected."""
    return _view(experiment_graph(EXPERIMENT_STATUS), "run")


def lifecycle(env):
    """Lifecycle with start/end pills, a decision diamond, a hold branch and loops, with run statuses."""
    return _view(lifecycle_graph(LIFECYCLE_STATUS), "gate")


def lifecycle_no_legend(env):
    view = _view(lifecycle_graph())
    view.set_legend_visible(False)
    return view


def decision_fan(env):
    """A three-way decision with a label on every branch and a rework loop: labels sit on their own connector."""
    return _view(decision_fan_graph(), "d")


def empty(env):
    return _view(FlowGraph())


SCREENS: dict[str, list] = {"FlowchartView": [experiment, experiment_running, lifecycle, lifecycle_no_legend, decision_fan, empty]}
# The toolbar strip is a text-less container: its buttons carry the Hebrew tooltips the walker checks on the view.
EXEMPT: set[str] = {"_FlowToolbar"}
MIN_SIZE: dict[str, tuple[int, int]] = {"FlowchartView": (960 - 220, 600 - 90)}
