"""Qt-free helpers of the workflow designer: labels, flow graph, problem navigation, advisories and diff text.

Everything here is plain data in, plain data out, so it is tested without a display. The widgets only render what
these functions return:

* ``build_flow_graph`` turns a ``VersionDescription`` into the ``FlowGraph`` of the preview diagram.
* ``collect_findings`` merges the service validation (``Problem``: blocks publishing) with the designer's own
  advisories (``Advisory``: non-blocking guidance) into one list, ``finding_target`` says where a finding lives.
* ``transition_hints`` judges one (from, to, kind) combination with the same rules as ``validate_draft`` (a test
  compares the two over every combination), so the transition dialog can warn before anything is saved.
* ``render_diff`` turns a ``VersionDiff`` into a tree of Hebrew lines for the publish dialog.
* ``unique_stage_name`` makes "<name> (copy)" names for duplicated stages.

The Hebrew texts come from the catalog (``wfd.*`` of ``he_ui_designer`` plus the ``wfdef.*`` keys of the service).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

from researchmanager.core import workflow_defs as wd
from researchmanager.core.workflow_defs_model import (
    BACKWARD_KINDS,
    FORWARD_KINDS,
    GateInfo,
    StageInfo,
    TransitionInfo,
    VersionDescription,
)
from researchmanager.i18n import ltr, t
from researchmanager.ui.widgets.flow_model import FlowEdge, FlowGraph, FlowNode

TAB_GENERAL = "general"
TAB_STEPS = "steps"
TAB_FIELDS = "fields"
TAB_DELIVERABLES = "deliverables"
TAB_GATES = "gates"
TAB_TRANSITIONS = "transitions"
TAB_DIAGRAM = "diagram"
TABS = (TAB_GENERAL, TAB_STEPS, TAB_FIELDS, TAB_DELIVERABLES, TAB_GATES, TAB_TRANSITIONS, TAB_DIAGRAM)

SEVERITY_ERROR = "error"
SEVERITY_WARNING = "warning"
VALUE_MAX = 60  # characters of a text value shown in the comparison

# -------------------------------------------------------------------------------------------------- labels


def kind_label(kind: str) -> str:
    """Hebrew name of a transition kind (advance / skip / branch / rework / reopen)."""
    return t(f"wfdef.kind.{kind}")


def kind_hint(kind: str) -> str:
    """One-line explanation of a transition kind."""
    return t(f"wfd.kind_hint.{kind}")


def gate_kind_label(kind: str) -> str:
    return t(f"wfdef.gate_kind.{kind}")


def gate_kind_hint(kind: str) -> str:
    return t(f"wfd.gate_hint.{kind}")


def applies_on_label(applies_on: str) -> str:
    return t(f"wfdef.applies_on.{applies_on}")


def basis_label(basis: str) -> str:
    return t(f"wfdef.basis.{basis}")


def status_label(status: str) -> str:
    return t(f"wfdef.status.{status}")


def yes_no(value: object) -> str:
    return t("common.yes") if value else t("common.no")


def stage_marks(stage: StageInfo) -> list[str]:
    """The marks of a stage as Hebrew words, in reading order (initial, terminal, optional)."""
    marks = []
    if stage.is_initial:
        marks.append(t("wfd.mark.initial"))
    if stage.is_terminal:
        marks.append(t("wfd.mark.terminal"))
    if stage.is_optional:
        marks.append(t("wfd.mark.optional"))
    return marks


def marks_text(stage: StageInfo) -> str:
    """Marks joined for a table cell; ``""`` for an ordinary stage."""
    return t("wfd.marks_join").join(stage_marks(stage))


def duration_text(stage: StageInfo) -> str:
    """"ימי עבודה: 5" or "ללא משך מתוכנן" (no number-agreement grammar)."""
    if stage.duration_days is None:
        return t("wfd.duration.none")
    return t("wfd.duration.value", basis=basis_label(stage.duration_basis), days=stage.duration_days)


def stage_option_label(stage: StageInfo) -> str:
    """"3. תכנון הניסוי" - the text of a stage in a combo box."""
    return t("wfd.stage_option", position=stage.position, name=stage.name)


def transition_gate_names(desc: VersionDescription, transition: TransitionInfo) -> list[GateInfo]:
    """Gates that guard a transition: the exit gates of its source and the entry gates of its target."""
    source = desc.stage_by_id(transition.from_stage_id)
    target = desc.stage_by_id(transition.to_stage_id)
    gates = [g for g in (source.gates if source else ()) if g.applies_on == "exit"]
    gates += [g for g in (target.gates if target else ()) if g.applies_on == "entry" and target is not source]
    return gates


def short_text(value: object, limit: int = VALUE_MAX) -> str:
    """A value on one line, cut at ``limit`` characters (the comparison must stay readable)."""
    text = " ".join(str(value).split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def unique_stage_name(existing: Iterable[str], base: str) -> str:
    """``base`` or the first free "<base> (copy)" / "<base> (copy N)" among ``existing`` stage names.

    Names are compared with the service's ``name_key`` (case, niqqud, final letters), the base is shortened so the
    result never exceeds ``NAME_MAX``.
    """
    taken = {wd.name_key(n) for n in existing}
    candidate, copies = base, 0
    while wd.name_key(candidate) in taken:
        copies += 1
        key = "wfdef.name.copy_first" if copies == 1 else "wfdef.name.copy_nth"
        overhead = len(t(key, name="", n=copies))
        candidate = t(key, name=base[: wd.NAME_MAX - overhead].rstrip(), n=copies)
    return candidate


# -------------------------------------------------------------------------------------------------- flow graph


def _node_tooltip(stage: StageInfo) -> str:
    lines = []
    if stage.owner_label:
        lines.append(t("wfd.tip.owner", value=stage.owner_label))
    if stage.reviewer_label:
        lines.append(t("wfd.tip.reviewer", value=stage.reviewer_label))
    if stage.duration_days is not None:
        lines.append(t("wfd.tip.duration", value=duration_text(stage)))
    if stage.gates:
        lines.append(t("wfd.tip.gates", value=", ".join(g.name for g in stage.gates)))
    return "\n".join(lines)


def build_flow_graph(desc: VersionDescription) -> FlowGraph:
    """Stages in order (optional ones as ``optional`` nodes), transitions as edges with their kind and label.

    The node key is the stage key (stable), so the selection of the diagram and of the list match across edits.
    Initial and terminal stages carry their mark as the node's second line; an optional stage keeps the diagram's
    own "optional" caption unless it carries more marks.
    """
    nodes = []
    for stage in desc.stages:
        marks = [m for m in stage_marks(stage) if m != t("wfd.mark.optional") or len(stage_marks(stage)) > 1]
        nodes.append(
            FlowNode(
                key=stage.stage_key,
                label=stage.name,
                kind="optional" if stage.is_optional else "stage",
                sublabel=t("wfd.marks_join").join(marks),
                tooltip=_node_tooltip(stage),
            )
        )
    edges = tuple(FlowEdge(tr.from_key, tr.to_key, tr.kind, tr.label or "") for tr in desc.transitions)
    return FlowGraph(tuple(nodes), edges)


# -------------------------------------------------------------------------------------------------- findings


@dataclass(frozen=True)
class Advisory:
    """Guidance that does not block publishing (the service validation only knows blocking problems)."""

    code: str
    stage_key: str | None
    params: tuple[tuple[str, str], ...] = ()

    def message(self) -> str:
        return t(f"wfd.advice.{self.code}", **dict(self.params))


@dataclass(frozen=True)
class Finding:
    """One line of the validation panel: a blocking problem or an advisory, already worded in Hebrew."""

    severity: str  # error | warning
    code: str
    stage_key: str | None
    message: str
    problem: wd.Problem | None = None


def advisories(desc: VersionDescription) -> list[Advisory]:
    """Non-blocking observations about a draft (truthful, cheap, in stage order)."""
    out: list[Advisory] = []
    for stage in desc.stages:
        for gate in stage.gates:
            if gate.kind == "approval" and not (gate.approver_label or "").strip():
                out.append(
                    Advisory("approval_no_approver", stage.stage_key, (("stage", stage.name), ("gate", gate.name)))
                )
        if stage.require_steps_done and not stage.step_templates:
            out.append(Advisory("steps_required_no_steps", stage.stage_key, (("stage", stage.name),)))
    return out


def collect_findings(problems: Sequence[wd.Problem], desc: VersionDescription) -> list[Finding]:
    """Blocking problems first (service order), then the advisories."""
    findings = [Finding(SEVERITY_ERROR, p.code, p.stage_key, p.message(), p) for p in problems]
    findings += [Finding(SEVERITY_WARNING, a.code, a.stage_key, a.message()) for a in advisories(desc)]
    return findings


@dataclass(frozen=True)
class Target:
    """Where a finding lives: the stage to select, the tab to show and (for transitions) the row to select."""

    stage_key: str | None
    tab: str
    transition_id: int | None = None


_TRANSITION_CODES = frozenset(
    {
        "terminal_has_forward",
        "transition_not_forward",
        "skip_skips_nothing",
        "skip_over_required",
        "rework_target_not_earlier",
        "reopen_from_non_terminal",
        "unreachable_stage",
        "dead_end_stage",
    }
)
_ELEMENT_TABS = {"gate": TAB_GATES, "deliverable": TAB_DELIVERABLES, "step_template": TAB_STEPS}


def _problem_transition(problem: wd.Problem, desc: VersionDescription) -> int | None:
    """The transition a geometry problem is about (source stage, kind and - when named - the target)."""
    params = dict(problem.params)
    kind = params.get("kind") or ("skip" if problem.code.startswith("skip") else None)
    if problem.stage_key is None or kind is None:
        return None
    candidates = [tr for tr in desc.transitions_from(problem.stage_key) if tr.kind == kind]
    other = params.get("other")
    for tr in candidates:
        target = desc.stage(tr.to_key)
        if target is not None and target.name == other:
            return tr.id
    return candidates[0].id if candidates else None


def finding_target(finding: Finding, desc: VersionDescription) -> Target:
    """The stage / tab / transition a finding should open (best effort; a stage may no longer exist)."""
    problem = finding.problem
    key = finding.stage_key if finding.stage_key and desc.stage(finding.stage_key) else None
    if problem is None:
        tab = {"approval_no_approver": TAB_GATES, "steps_required_no_steps": TAB_STEPS}.get(finding.code, TAB_GENERAL)
        return Target(key, tab)
    code = problem.code
    if code in _TRANSITION_CODES:
        return Target(key, TAB_TRANSITIONS, _problem_transition(problem, desc))
    if code == "deliverable_gate_empty":
        return Target(key, TAB_DELIVERABLES)
    if code == "required_field_archived":
        return Target(key, TAB_FIELDS)
    if code in ("empty_name", "element_stage_missing"):
        what = dict(problem.params).get("what", "stage")
        return Target(key, _ELEMENT_TABS.get(what, TAB_GENERAL))
    return Target(key, TAB_GENERAL)


# -------------------------------------------------------------------------------------------------- transition rules


def transition_hints(
    stages: Sequence[StageInfo], from_id: int, to_id: int, kind: str
) -> list[wd.Problem]:
    """The ``validate_draft`` problems that a transition (from, to, kind) would cause, judged on ``stages``.

    Same rules as ``workflow_defs_validate._check_transition`` (``tests/test_ui_designer.py`` compares them over
    every combination of a sample definition): forward kinds must go to a later stage and may not leave a
    terminal stage, a skip must bypass at least one stage and only optional ones, rework / reopen must go back (or
    stay), a reopen must start at a terminal stage. The stages' order is the order of ``stages``.
    """
    index = {s.id: i for i, s in enumerate(stages)}
    if from_id not in index or to_id not in index:
        return []
    src, dst = index[from_id], index[to_id]
    from_row, to_row = stages[src], stages[dst]
    names = {"stage": from_row.name, "other": to_row.name, "kind": kind}
    key = from_row.stage_key

    def problem(code: str, **params: str) -> wd.Problem:
        return wd.Problem(code, key, code, tuple((params or names).items()))

    out: list[wd.Problem] = []
    if kind in FORWARD_KINDS:
        if from_row.is_terminal:
            out.append(problem("terminal_has_forward"))
        if dst <= src:
            out.append(problem("transition_not_forward"))
        elif kind == "skip":
            between = stages[src + 1 : dst]
            if not between:
                out.append(problem("skip_skips_nothing", stage=from_row.name, other=to_row.name))
            else:
                required = [s.name for s in between if not s.is_optional]
                if required:
                    out.append(problem("skip_over_required", stage=from_row.name, other=", ".join(required)))
    elif kind in BACKWARD_KINDS:
        if dst > src:
            out.append(problem("rework_target_not_earlier"))
        if kind == "reopen" and not from_row.is_terminal:
            out.append(problem("reopen_from_non_terminal"))
    return out


# -------------------------------------------------------------------------------------------------- comparison


@dataclass(frozen=True)
class DiffNode:
    """One line of the version comparison (``status``: added / removed / changed / info) and its details."""

    text: str
    status: str
    children: tuple[DiffNode, ...] = ()


def format_change_value(field: str, value: object) -> str:
    """A changed attribute value as Hebrew text (booleans, enumerations, numbers; empty values read "ריק")."""
    if value is None or value == "":
        return t("wfd.diff.empty_value")
    if isinstance(value, bool):
        return yes_no(value)
    if field == "duration_basis":
        return basis_label(str(value))
    if field == "kind":
        return gate_kind_label(str(value))
    if field == "applies_on":
        return applies_on_label(str(value))
    if field == "color":
        return ltr(value)
    return short_text(value)


def _field_label(field: str) -> str:
    return t(f"wfdef.diff.field.{field}")


def _change_text(change: wd.Change) -> str:
    if change.field == "order":
        return t("wfd.diff.order_changed", old=change.old, new=change.new)
    return t(
        "wfd.diff.value_changed",
        field=_field_label(change.field),
        old=format_change_value(change.field, change.old),
        new=format_change_value(change.field, change.new),
    )


def _item_nodes(element: str, items: Iterable[wd.ItemDiff]) -> list[DiffNode]:
    nodes = []
    for item in items:
        label = t(f"wfd.diff.item_{item.status}", element=t(f"wfdef.element.{element}"), name=short_text(item.name))
        details = tuple(DiffNode(_change_text(c), "info") for c in item.changes)
        nodes.append(DiffNode(label, item.status, details))
    return nodes


def _stage_children(diff: wd.StageDiff) -> tuple[DiffNode, ...]:
    children = [DiffNode(_change_text(c), "info") for c in diff.changes]
    children += _item_nodes("gate", diff.gates)
    children += _item_nodes("deliverable", diff.deliverables)
    children += _item_nodes("step_template", diff.step_templates)
    children += _item_nodes("required_field", diff.required_fields)
    return tuple(children)


def _stage_node(diff: wd.StageDiff) -> DiffNode:
    if diff.status == "added":
        return DiffNode(t("wfd.diff.stage_added", name=short_text(diff.new_name or "")), "added", _stage_children(diff))
    if diff.status == "removed":
        return DiffNode(
            t("wfd.diff.stage_removed", name=short_text(diff.old_name or "")), "removed", _stage_children(diff)
        )
    if diff.renamed:
        text = t("wfd.diff.stage_renamed", old=short_text(diff.old_name or ""), new=short_text(diff.new_name or ""))
    else:
        text = t("wfd.diff.stage_changed", name=short_text(diff.new_name or ""))
    return DiffNode(text, "changed", _stage_children(diff))


def _transition_text(item: wd.ItemDiff, names: Mapping[str, str]) -> str:
    ref = item.ref  # "from>to:kind"
    path, _, kind = ref.rpartition(":")
    source, _, target = path.partition(">")
    text = t(
        f"wfd.diff.transition_{item.status}",
        source=short_text(names.get(source, source)),
        target=short_text(names.get(target, target)),
        kind=kind_label(kind),
    )
    if item.name != ref:
        text = t("wfd.diff.transition_with_label", text=text, label=short_text(item.name))
    return text


def render_diff(diff: wd.VersionDiff, names: Mapping[str, str]) -> list[DiffNode]:
    """The comparison as a tree: one node per added / removed / changed / moved stage, then the transitions.

    ``names`` maps stage keys of either version to their display names (moved stages and transitions carry only
    keys). An empty comparison is a single "no changes" line.
    """
    nodes = [_stage_node(d) for d in diff.stages]
    for move in diff.moved_stages:
        nodes.append(
            DiffNode(
                t("wfd.diff.stage_moved", name=short_text(names.get(move.stage_key, move.stage_key)),
                  old=move.old_index, new=move.new_index),
                "changed",
            )
        )
    for item in diff.transitions:
        children = tuple(DiffNode(_change_text(c), "info") for c in item.changes)
        nodes.append(DiffNode(_transition_text(item, names), item.status, children))
    if not nodes:
        return [DiffNode(t("wfd.diff.no_changes"), "info")]
    return nodes


def diff_summary(diff: wd.VersionDiff) -> str:
    """"שלבים שנוספו: 1 · שלבים שהוסרו: 0 · ..." - one line of counts for the head of the comparison."""
    changed_transitions = len(diff.transitions)
    return t(
        "wfd.diff.summary",
        added=len(diff.added_stages),
        removed=len(diff.removed_stages),
        changed=len(diff.changed_stages),
        moved=len(diff.moved_stages),
        transitions=changed_transitions,
    )


def stage_names(*descriptions: VersionDescription) -> dict[str, str]:
    """Stage key -> name over several versions (later versions win), for ``render_diff``."""
    names: dict[str, str] = {}
    for desc in descriptions:
        names.update({s.stage_key: s.name for s in desc.stages})
    return names


# Re-exported so the widgets need only this module for the read model they render.
__all__ = [
    "TABS", "TAB_GENERAL", "TAB_STEPS", "TAB_FIELDS", "TAB_DELIVERABLES", "TAB_GATES", "TAB_TRANSITIONS",
    "TAB_DIAGRAM", "SEVERITY_ERROR", "SEVERITY_WARNING", "Advisory", "DiffNode", "Finding", "Target",
    "advisories", "applies_on_label", "basis_label", "build_flow_graph", "collect_findings",
    "diff_summary", "duration_text", "finding_target", "format_change_value", "gate_kind_hint", "gate_kind_label",
    "kind_hint", "kind_label", "marks_text", "render_diff", "short_text", "stage_marks", "stage_names",
    "stage_option_label", "status_label", "transition_gate_names", "transition_hints", "unique_stage_name",
    "yes_no",
]
