"""Structural validation of a workflow version (normally a draft) before it can be published.

``validate_draft`` is a pure read: it never changes anything and works in read-only sessions. It returns *every*
problem (not only the first) so the editor can show them all. Rework loops are valid; the checks below only
enforce that the process graph is something an instance can actually run.

Problem codes (``PROBLEM_CODES``; Hebrew text under ``wfdef.problem.<code>``):

``no_stages`` ``no_initial_stage`` ``multiple_initial_stages`` ``initial_stage_optional`` ``bad_stage_key``
``duplicate_stage_name`` ``empty_name`` ``unreachable_stage`` ``dead_end_stage`` ``terminal_has_forward``
``transition_not_forward`` ``skip_skips_nothing`` ``skip_over_required`` ``rework_target_not_earlier``
``reopen_from_non_terminal`` ``element_stage_missing`` ``deliverable_gate_empty`` ``required_field_archived``

Not reported because the database makes them impossible: duplicate stage keys (``UNIQUE (version_id, stage_key)``;
a clash between names is ``duplicate_stage_name``), transitions between versions (trigger), duplicate transitions
(``UNIQUE``). Names count as equal when they differ only by case, niqqud, final letters or invisible marks
(``workflow_defs_text.name_key``), and a name made only of invisible characters is ``empty_name``. A required field
is ``required_field_archived`` when the field OR its work type is archived (neither can be newly required). Two checks exist only for rows written
behind the service's back: ``multiple_initial_stages`` (partial unique index) and ``bad_stage_key`` (the migration's
GLOB only constrains the first character).
"""

from __future__ import annotations

import sqlite3
from collections import deque
from dataclasses import dataclass

from researchmanager.core.workflow_defs_model import (
    BACKWARD_KINDS,
    FORWARD_KINDS,
    STAGE_KEY_RE,
    get_version,
)
from researchmanager.core.workflow_defs_text import is_blank, name_key
from researchmanager.i18n import t

__all__ = ["PROBLEM_CODES", "Problem", "validate_draft"]

PROBLEM_CODES = (
    "no_stages",
    "no_initial_stage",
    "multiple_initial_stages",
    "initial_stage_optional",
    "bad_stage_key",
    "duplicate_stage_name",
    "empty_name",
    "unreachable_stage",
    "dead_end_stage",
    "terminal_has_forward",
    "transition_not_forward",
    "skip_skips_nothing",
    "skip_over_required",
    "rework_target_not_earlier",
    "reopen_from_non_terminal",
    "element_stage_missing",
    "deliverable_gate_empty",
    "required_field_archived",
)


@dataclass(frozen=True)
class Problem:
    """One reason a version cannot be published.

    ``detail`` is a short English technical sentence (log / technical pane). The user-facing text is
    ``message()``, built from ``code`` and ``params`` (a tuple of pairs so the object stays hashable).
    """

    code: str
    stage_key: str | None
    detail: str
    params: tuple[tuple[str, str], ...] = ()

    def message(self) -> str:
        """Hebrew sentence for the editor. Placeholders: ``stage`` (stage name), ``other``, ``kind``, ``what``."""
        values = dict(self.params)
        if "kind" in values:
            values["kind"] = t(f"wfdef.kind.{values['kind']}")
        if "what" in values:
            values["what"] = t(f"wfdef.element.{values['what']}")
        values.setdefault("stage", self.stage_key or "")
        values.setdefault("other", "")
        values.setdefault("kind", "")
        values.setdefault("what", "")
        return t(f"wfdef.problem.{self.code}", **values)


def _problem(code: str, stage_key: str | None, detail: str, **params: str) -> Problem:
    return Problem(code, stage_key, detail, tuple(params.items()))


class _Graph:
    """Stages in display order plus transitions, loaded once for all checks."""

    def __init__(self, conn: sqlite3.Connection, version_id: int) -> None:
        self.stages = conn.execute(
            "SELECT id, stage_key, name, is_optional, is_initial, is_terminal FROM stage_def "
            "WHERE version_id = ? ORDER BY position, id",
            (version_id,),
        ).fetchall()
        self.index = {row["id"]: i for i, row in enumerate(self.stages)}
        self.transitions = conn.execute(
            "SELECT t.id, t.from_stage_id, t.to_stage_id, t.kind FROM transition_def t "
            "JOIN stage_def f ON f.id = t.from_stage_id WHERE t.version_id = ? "
            "ORDER BY f.position, f.id, t.position, t.id",
            (version_id,),
        ).fetchall()

    def name(self, stage_id: int) -> str:
        return self.stages[self.index[stage_id]]["name"]

    def key(self, stage_id: int) -> str:
        return self.stages[self.index[stage_id]]["stage_key"]

    def outgoing_forward(self, stage_id: int) -> bool:
        return any(t["from_stage_id"] == stage_id and t["kind"] in FORWARD_KINDS for t in self.transitions)


# ------------------------------------------------------------------------------------------------ stage checks


def _check_initial(graph: _Graph) -> list[Problem]:
    initial = [s for s in graph.stages if s["is_initial"]]
    if not initial:
        return [_problem("no_initial_stage", None, "the version has no initial stage")]
    out = []
    if len(initial) > 1:
        out.append(_problem("multiple_initial_stages", None, f"{len(initial)} stages are marked initial"))
    for stage in initial:
        if stage["is_optional"]:
            out.append(
                _problem("initial_stage_optional", stage["stage_key"], "the initial stage cannot be optional",
                         stage=stage["name"])
            )
    return out


def _check_stage_identity(graph: _Graph) -> list[Problem]:
    out: list[Problem] = []
    seen: dict[str, str] = {}
    for stage in graph.stages:
        key, name = stage["stage_key"], stage["name"]
        if not STAGE_KEY_RE.fullmatch(key):
            out.append(_problem("bad_stage_key", key, f"stage key {key!r} is not [a-z][a-z0-9_]{{1,63}}", stage=name))
        if is_blank(name):
            out.append(_problem("empty_name", key, "stage name is blank", what="stage", stage=key))
            continue
        first = seen.setdefault(name_key(name), key)
        if first != key:
            out.append(_problem("duplicate_stage_name", key, f"same name as stage {first!r}", stage=name))
    return out


def _check_reachability(graph: _Graph) -> list[Problem]:
    initial = [s["id"] for s in graph.stages if s["is_initial"]]
    if not initial:
        return []  # already reported; a reachability report would only add noise
    reached = set(initial)
    queue = deque(initial)
    while queue:
        current = queue.popleft()
        for tr in graph.transitions:
            if tr["from_stage_id"] == current and tr["to_stage_id"] not in reached:
                reached.add(tr["to_stage_id"])
                queue.append(tr["to_stage_id"])
    return [
        _problem("unreachable_stage", s["stage_key"], "no path from the initial stage", stage=s["name"])
        for s in graph.stages
        if s["id"] not in reached
    ]


def _check_dead_ends(graph: _Graph) -> list[Problem]:
    return [
        _problem("dead_end_stage", s["stage_key"], "non-terminal stage without advance/skip/branch", stage=s["name"])
        for s in graph.stages
        if not s["is_terminal"] and not graph.outgoing_forward(s["id"])
    ]


# ------------------------------------------------------------------------------------------------ transitions


def _check_skip(graph: _Graph, src: int, dst: int) -> list[Problem]:
    between = graph.stages[src + 1 : dst]
    from_row = graph.stages[src]
    if not between:
        return [
            _problem("skip_skips_nothing", from_row["stage_key"], "skip transition bypasses no stage",
                     stage=from_row["name"], other=graph.stages[dst]["name"])
        ]
    required = [s["name"] for s in between if not s["is_optional"]]
    if required:
        return [
            _problem("skip_over_required", from_row["stage_key"], "skip bypasses non-optional stage(s)",
                     stage=from_row["name"], other=", ".join(required))
        ]
    return []


def _check_transition(graph: _Graph, tr: sqlite3.Row) -> list[Problem]:
    src, dst = graph.index[tr["from_stage_id"]], graph.index[tr["to_stage_id"]]
    from_row, to_row = graph.stages[src], graph.stages[dst]
    kind = tr["kind"]
    names = {"stage": from_row["name"], "other": to_row["name"], "kind": kind}
    key = from_row["stage_key"]
    out: list[Problem] = []
    if kind in FORWARD_KINDS:
        if from_row["is_terminal"]:
            out.append(_problem("terminal_has_forward", key, f"{kind} leaves a terminal stage", **names))
        if dst <= src:
            out.append(_problem("transition_not_forward", key, f"{kind} must target a later stage", **names))
        elif kind == "skip":
            out.extend(_check_skip(graph, src, dst))
    elif kind in BACKWARD_KINDS:
        if dst > src:
            out.append(_problem("rework_target_not_earlier", key, f"{kind} must target an earlier stage", **names))
        if kind == "reopen" and not from_row["is_terminal"]:
            out.append(_problem("reopen_from_non_terminal", key, "reopen must start at a terminal stage", **names))
    return out


# ------------------------------------------------------------------------------------------------ elements

_ELEMENT_SQL = {
    "gate": "SELECT e.id, e.name, e.version_id, s.version_id AS stage_version, s.stage_key, s.name AS stage_name "
    "FROM gate_def e JOIN stage_def s ON s.id = e.stage_id WHERE e.version_id = ? OR s.version_id = ?",
    "deliverable": "SELECT e.id, e.name, e.version_id, s.version_id AS stage_version, s.stage_key, "
    "s.name AS stage_name FROM deliverable_def e JOIN stage_def s ON s.id = e.stage_id "
    "WHERE e.version_id = ? OR s.version_id = ?",
    "step_template": "SELECT e.id, e.name, e.version_id, s.version_id AS stage_version, s.stage_key, "
    "s.name AS stage_name FROM step_template e JOIN stage_def s ON s.id = e.stage_id "
    "WHERE e.version_id = ? OR s.version_id = ?",
}


def _check_elements(conn: sqlite3.Connection, version_id: int) -> list[Problem]:
    out: list[Problem] = []
    for what, sql in _ELEMENT_SQL.items():
        for row in conn.execute(sql, (version_id, version_id)).fetchall():
            if row["version_id"] != row["stage_version"]:
                out.append(
                    _problem("element_stage_missing", None, f"{what} {row['id']} points at a stage of another version",
                             what=what, other=row["name"])
                )
            elif is_blank(row["name"]):
                out.append(_problem("empty_name", row["stage_key"], f"{what} name is blank", what=what,
                                    stage=row["stage_name"]))
    return out


def _check_deliverable_gates(conn: sqlite3.Connection, version_id: int) -> list[Problem]:
    rows = conn.execute(
        "SELECT s.stage_key, s.name FROM stage_def s WHERE s.version_id = ? "
        "AND EXISTS (SELECT 1 FROM gate_def g WHERE g.stage_id = s.id AND g.kind = 'deliverable') "
        "AND NOT EXISTS (SELECT 1 FROM deliverable_def d WHERE d.stage_id = s.id) ORDER BY s.position, s.id",
        (version_id,),
    ).fetchall()
    return [
        _problem("deliverable_gate_empty", r["stage_key"], "deliverable gate but the stage defines no deliverable",
                 stage=r["name"])
        for r in rows
    ]


def _check_required_fields(conn: sqlite3.Connection, version_id: int) -> list[Problem]:
    rows = conn.execute(
        "SELECT s.stage_key, s.name, f.key, f.label, f.archived_at AS field_archived_at "
        "FROM stage_required_field r JOIN stage_def s ON s.id = r.stage_id "
        "JOIN field_definition f ON f.id = r.field_id JOIN work_type w ON w.id = f.work_type_id "
        "WHERE s.version_id = ? AND (f.archived_at IS NOT NULL OR w.archived_at IS NOT NULL) "
        "ORDER BY s.position, s.id, f.key",
        (version_id,),
    ).fetchall()
    return [
        _problem(
            "required_field_archived",
            r["stage_key"],
            f"required field {r['key']!r} is archived"
            if r["field_archived_at"] is not None
            else f"required field {r['key']!r} belongs to an archived work type",
            stage=r["name"],
            other=r["label"],
        )
        for r in rows
    ]


# ------------------------------------------------------------------------------------------------ entry point


def validate_draft(conn: sqlite3.Connection, version_id: int) -> list[Problem]:
    """All structural problems of a version; an empty list means it can be published.

    Accepts any version (published ones are expected to come back clean). Raises ``entity_not_found`` for an
    unknown id. Never writes.
    """
    get_version(conn, version_id)
    graph = _Graph(conn, version_id)
    if not graph.stages:
        return [_problem("no_stages", None, "the version has no stages")]
    problems = _check_initial(graph) + _check_stage_identity(graph)
    problems += _check_reachability(graph) + _check_dead_ends(graph)
    for tr in graph.transitions:
        problems += _check_transition(graph, tr)
    problems += _check_elements(conn, version_id)
    problems += _check_deliverable_gates(conn, version_id)
    problems += _check_required_fields(conn, version_id)
    return problems
