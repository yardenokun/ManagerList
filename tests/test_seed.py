"""Seed: Hebrew defaults and the two built-in templates (experiments, seven-stage lifecycle).

Part 1 pins the exact seeded contents (classification, work types and their fields, both workflows), part 2 the
template files (canonical, safe YAML, Hebrew only), part 3 idempotence and atomicity, part 4 the restore rule (a
built-in row is found by the key stored in its uid, never by its Hebrew name), part 5 the cases around it
(existing workspaces, read-only, performance) and part 6 the proof that the workflow engine accepts the shipped
templates (it starts real instances from them).
"""

from __future__ import annotations

import ast
import dataclasses
import json
import re
import sqlite3
import sys
import time
from functools import partial
from pathlib import Path

import pytest
import yaml
from test_i18n_catalog import LATIN_ALLOWLIST

from researchmanager import app_paths
from researchmanager.core import classification as cls
from researchmanager.core import seed, seed_data, store
from researchmanager.core import workflow_defs as wd
from researchmanager.core import workflow_io as wio
from researchmanager.core import workspace as ws
from researchmanager.core import worktypes as wt
from researchmanager.core.constants import STATES
from researchmanager.database import migrate as mig
from researchmanager.database.connection import connect, tx
from researchmanager.database.migrations import m0001_core
from researchmanager.errors import ReadOnlyWorkspace, RMError, WorkspaceError
from researchmanager.i18n import t
from researchmanager.i18n.he import STRINGS

# ------------------------------------------------------------------------------------------------ expected data
# Written out here on purpose (not imported from seed_data): the test is the second copy that must agree.

CATEGORIES = ("מחקר ופיתוח", "פיתוח", "ניסויים", "חישובים", "רכש", "ציוד", "תחזוקה", "ניהול", "תיעוד", "פגישות",
              "הכשרה", "אישי", "אחר")
PRIORITIES = ("דחוף", "גבוהה", "בינונית", "נמוכה")
STATUS_LABELS = (("טרם התחיל", "not_started"), ("בביצוע", "in_progress"), ("בהמתנה", "waiting"),
                 ("חסום", "blocked"), ("מוקפא", "on_hold"), ("הושלם", "completed"), ("בוטל", "cancelled"))

EXPERIMENT_STAGES = (
    ("goal", "הגדרת מטרת הניסוי"), ("design", "תכנון הניסוי"), ("prepare", "הכנות ואישורים"),
    ("calibrate", "כיול ובדיקת מוכנות"), ("execute", "ביצוע הניסוי"), ("analyze", "עיבוד וניתוח נתונים"),
    ("verify", "אימות ובקרת תוצאות"), ("summarize", "סיכום ותיעוד"),
)
LIFECYCLE_STAGES = (
    ("discovery", "גילוי ותיאום פנימי"), ("market", "חקר שוק וסינון ספקים"), ("tender", "מכרז ובחירת ספק"),
    ("trials", "ניסויים ואימות"), ("contract", "התקשרות והסדרה משפטית"), ("delivery", "ביצוע, מעקב ובקרה"),
    ("launch", "השקה, העברה וסגירה"),
)
EXPERIMENT_FIELDS = (  # key, label, data type
    ("experiment_id", "מזהה ניסוי", "text"), ("research_question", "שאלת מחקר", "longtext"),
    ("objective", "מטרה / השערה", "longtext"), ("protocol_version", "גרסת פרוטוקול", "text"),
    ("materials", "דגימות וחומרים", "longtext"), ("variables", "משתנים ותנאים", "longtext"),
    ("equipment", "ציוד", "text"), ("operator", "מבצע הניסוי", "person"),
    ("repetitions", "מספר חזרות", "number"), ("run_date", "תאריך ביצוע", "date"),
    ("acceptance_criteria", "קריטריוני קבלה", "longtext"), ("raw_data_link", "קישור לנתונים גולמיים", "resource"),
    ("results", "תוצאות", "longtext"), ("deviations", "סטיות", "longtext"), ("conclusions", "מסקנות", "longtext"),
    ("reviewer", "בודק", "person"), ("outcome", "תוצאת הניסוי", "choice"),
)
OUTCOMES = (("success", "הושלם בהצלחה"), ("incomplete", "לא הושלם"), ("inconclusive", "לא חד-משמעי"),
            ("failed", "נכשל"))

EXPERIMENT_TRANSITIONS = {
    ("goal", "design", "advance"), ("design", "prepare", "advance"), ("prepare", "calibrate", "advance"),
    ("calibrate", "execute", "advance"), ("execute", "analyze", "advance"), ("analyze", "verify", "advance"),
    ("verify", "summarize", "advance"),
    ("design", "calibrate", "skip"), ("design", "execute", "skip"), ("prepare", "execute", "skip"),
    ("execute", "execute", "rework"), ("verify", "execute", "rework"), ("verify", "design", "rework"),
    ("summarize", "verify", "reopen"),
}
LIFECYCLE_TRANSITIONS = {
    ("discovery", "market", "advance"), ("market", "tender", "advance"), ("tender", "trials", "advance"),
    ("trials", "contract", "advance"), ("contract", "delivery", "advance"), ("delivery", "launch", "advance"),
    ("discovery", "tender", "skip"), ("discovery", "trials", "skip"), ("market", "trials", "skip"),
    ("trials", "delivery", "skip"),
    ("trials", "trials", "rework"), ("trials", "tender", "rework"), ("delivery", "delivery", "rework"),
    ("delivery", "trials", "rework"), ("launch", "delivery", "rework"),
    ("launch", "delivery", "reopen"),
}
LIFECYCLE_DELIVERABLES = {
    "discovery": ["הצדקה עסקית ואמנת פרויקט", "מסמך דרישות (PRD/BRD)", "דיון בארכיטקטורה והערות (RFD/RFC)"],
    "market": ["הסכם סודיות (NDA)", "בקשת מידע (RFI)", "בקשה להדגמה (RFD)", "רשימה קצרה של ספקים",
               "הערכת הדגמות"],
    "tender": ["בקשה להצעות (RFP)", "בקשה להצעת מחיר (RFQ)", "הצעות ומחירים שהתקבלו", "מטריצת החלטה משוקללת",
               "נימוק לבחירת הספק"],
    "trials": ["קריטריוני קבלה", "הוכחת היתכנות (PoC)", "אב-טיפוס או מוצר מינימלי (MVP)",
               "פיילוט או ניסוי מבוקר", "ראיות ותוצאות", "תיעוד ההחלטה"],
    "contract": ["מסמך כוונות (LOI/MOU)", "הסכם מסגרת (MSA)", "הגדרת עבודה (SOW)", "הסכם רמת שירות (SLA)"],
    "delivery": ["פגישת פתיחה", "פירוט עבודה (WBS)", "בדיקות איכות (QA)", "בדיקות קבלה (UAT)", "ראיות קבלה",
                 "בקשות שינוי (CR)", "דוחות סטטוס", "יומן סיכונים ותקלות"],
    "launch": ["תכנית השקה ומעבר", "אישור סופי ותעודת קבלה", "מדריכי תפעול ותחזוקה", "מסמכי העברה",
               "תחקיר לקחים", "התחייבויות פתוחות"],
}
ACRONYMS = ("PRD", "BRD", "RFD", "RFC", "NDA", "RFI", "RFP", "RFQ", "PoC", "MVP", "LOI", "MOU", "MSA", "SOW",
            "SLA", "QA", "UAT", "CR", "WBS", "ROI")

# Tables a seed must never fill: configuration only, no records.
RECORD_TABLES = (
    "person", "project", "task", "step", "project_member", "task_member", "comment", "tag", "subject",
    "task_field_value", "project_field_value", "task_dependency", "progress_history", "deadline_history",
    "workflow_instance", "stage_instance", "deliverable_instance", "gate_decision", "transition_event",
    "workflow_migration",
)


# ------------------------------------------------------------------------------------------------ helpers


def table_names(conn: sqlite3.Connection) -> list[str]:
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'")
    return sorted(r[0] for r in rows)


def snapshot(conn: sqlite3.Connection, *, skip: tuple[str, ...] = ()) -> dict[str, list[tuple]]:
    """Every row of every table (order-independent), to prove that nothing changed."""
    return {
        name: sorted((tuple(r) for r in conn.execute("SELECT * FROM " + name)), key=repr)
        for name in table_names(conn)
        if name not in skip
    }


def count(conn: sqlite3.Connection, table: str) -> int:
    return conn.execute("SELECT COUNT(*) FROM " + table).fetchone()[0]


def audit_ops(conn: sqlite3.Connection) -> list[str]:
    return [r[0] for r in conn.execute("SELECT operation FROM audit_log ORDER BY id")]


def workflow(conn: sqlite3.Connection, key: str) -> wd.VersionDescription:
    """The published version of a built-in workflow."""
    row = seed.builtin_row(conn, "workflow", key)
    assert row is not None, key
    version_id = wd.get_definition(conn, row["id"]).published_version_id
    assert version_id is not None
    return wd.describe_version(conn, version_id)


def label_of(conn: sqlite3.Connection, table: str, row_id: int) -> str:
    return conn.execute("SELECT name FROM " + table + " WHERE id = ?", (row_id,)).fetchone()[0]


def partial_state(session, *kinds: str) -> None:
    """Build part of the seed through its own internals (a workspace that has some built-ins but not others)."""
    helper = seed.SeedSession(session.conn)
    with tx(session.conn):
        if "classification" in kinds:
            seed._ensure_classification(helper)
        if "experiments_type" in kinds:
            spec = seed_data.WORK_TYPES[0]
            seed._ensure(helper, "work_type", spec.key, spec.name, partial(seed._create_work_type, helper, spec))


# ================================================================================================ 1. contents


def test_categories_are_the_thirteen_of_the_spec_in_order(session):
    rows = cls.list_categories(session.conn)
    assert tuple(r["name"] for r in rows) == CATEGORIES
    assert all(r["archived_at"] is None and re.fullmatch(r"#[0-9a-f]{6}", r["color"]) for r in rows)
    assert len({r["color"] for r in rows}) == len(rows)  # told apart in a chart
    for key, name, _ in seed_data.CATEGORIES:
        assert seed.builtin_row(session.conn, "category", key)["name"] == name


def test_priorities_have_ranks_one_to_four_and_colours(session):
    rows = cls.list_priorities(session.conn)
    assert tuple(r["name"] for r in rows) == PRIORITIES
    assert [r["rank"] for r in rows] == [1, 2, 3, 4]
    assert all(re.fullmatch(r"#[0-9a-f]{6}", r["color"]) for r in rows)


def test_status_labels_map_to_the_seven_states_with_one_default_each(session):
    rows = cls.list_status_labels(session.conn)
    assert tuple((r["name"], r["semantic"]) for r in rows) == STATUS_LABELS
    assert {r["semantic"] for r in rows} == set(STATES)
    defaults = session.conn.execute(
        "SELECT semantic, COUNT(*) FROM status_label WHERE is_default = 1 AND archived_at IS NULL GROUP BY semantic"
    ).fetchall()
    assert {r[0]: r[1] for r in defaults} == dict.fromkeys(STATES, 1)
    for state in STATES:
        assert cls.default_status_label(session.conn, state)["name"] == dict((s, n) for n, s in STATUS_LABELS)[state]


def test_the_seed_creates_configuration_only_never_records(session):
    conn = session.conn
    existing = set(table_names(conn))
    assert {"person", "project", "task", "step", "workflow_instance", "gate_decision"} <= existing
    for table in RECORD_TABLES:
        if table in existing:
            assert count(conn, table) == 0, table
    assert count(conn, "subject") == 0 and count(conn, "tag") == 0  # the user's own vocabulary


def test_a_new_workspace_audit_log_is_one_seed_row_and_the_creation_row(session):
    assert audit_ops(session.conn) == ["defaults_seeded", "workspace_created"]
    row = session.conn.execute("SELECT actor_label FROM audit_log WHERE operation = 'defaults_seeded'").fetchone()
    assert row[0] == t("seed.actor")
    assert t("audit.op.defaults_seeded") != t("audit.op.unknown")


def test_both_work_types_are_builtin_linked_and_applied_to_the_right_entities(session):
    conn = session.conn
    experiments = seed.builtin_row(conn, "work_type", "experiments")
    lifecycle = seed.builtin_row(conn, "work_type", "lifecycle7")
    assert [r["name"] for r in wt.list_work_types(conn)] == ["ניהול ניסויים", "מחזור חיי פרויקט"]
    for row in (experiments, lifecycle):
        assert row["is_builtin"] == 1 and row["archived_at"] is None
        assert row["icon"] in wt.icon_names() and re.fullmatch(r"#[0-9a-f]{6}", row["color"])
        assert row["description"] and row["default_progress_mode"] == "auto"
    assert (experiments["applies_task"], experiments["applies_project"], experiments["applies_subproject"]) == (1, 1, 1)
    assert (lifecycle["applies_task"], lifecycle["applies_project"], lifecycle["applies_subproject"]) == (0, 1, 1)
    assert label_of(conn, "category", experiments["default_category_id"]) == "ניסויים"
    assert lifecycle["default_category_id"] is None  # a lifecycle spans categories: nothing assumed
    for work_type, key in ((experiments, "experiments"), (lifecycle, "lifecycle7")):
        definition = seed.builtin_row(conn, "workflow", key)
        assert work_type["default_workflow_id"] == definition["id"]


def test_experiment_fields_describe_through_the_work_type_service(session):
    conn = session.conn
    specs = wt.describe_fields(conn, seed.builtin_row(conn, "work_type", "experiments")["id"])
    assert [(s.key, s.label, s.data_type) for s in specs] == list(EXPERIMENT_FIELDS)
    assert [s.position for s in specs] == list(range(1, 18))
    assert not any(s.required or s.archived for s in specs)  # optional unless a stage of the workflow demands it
    assert all(s.help for s in specs) and all(s.uid for s in specs)
    by_key = {s.key: s for s in specs}
    assert by_key["repetitions"].unit == "חזרות" and dict(by_key["repetitions"].rules) == {"min": 1}
    assert dict(by_key["experiment_id"].rules) == {"max_length": 60}
    assert by_key["equipment"].data_type == "text"  # free text: a fixed list would be an invented inventory
    outcome = by_key["outcome"]
    assert [(c.key, c.label) for c in outcome.choices] == list(OUTCOMES)
    assert all(not c.archived and c.color for c in outcome.choices)
    assert "נפרדת ממצב הביצוע" in outcome.help  # the outcome is not the execution state of the task


def test_the_lifecycle_work_type_has_no_invented_fields(session):
    conn = session.conn
    assert wt.describe_fields(conn, seed.builtin_row(conn, "work_type", "lifecycle7")["id"]) == []


# ------------------------------------------------------------------------------------------------ workflows


@pytest.mark.parametrize("key", seed.TEMPLATE_STEMS)
def test_both_workflows_are_published_version_one_builtin_and_valid(session, key):
    conn = session.conn
    row = seed.builtin_row(conn, "workflow", key)
    info = wd.get_definition(conn, row["id"])
    assert info.is_builtin and not info.archived and info.version_count == 1
    assert info.published_version_no == 1 and info.draft_version_id is None and info.instance_count == 0
    version = wd.get_version(conn, info.published_version_id)
    assert version.status == "published" and version.published_at and version.notes == t("seed.version_note")
    assert wd.validate_draft(conn, version.id) == []  # zero problems


def test_the_experiment_workflow_has_the_eight_stages_of_the_spec(session):
    described = workflow(session.conn, "experiments")
    assert [(s.stage_key, s.name) for s in described.stages] == list(EXPERIMENT_STAGES)
    assert [s.position for s in described.stages] == list(range(1, 9))
    stages = {s.stage_key: s for s in described.stages}
    assert [s.stage_key for s in described.stages if s.is_initial] == ["goal"]
    assert [s.stage_key for s in described.stages if s.is_terminal] == ["summarize"]
    # stages 3 and 4 are optional: a simple experiment needs no preparation or calibration
    assert {k for k, s in stages.items() if s.is_optional} == {"prepare", "calibrate"}
    for stage in described.stages:
        assert stage.description and stage.entry_criteria and stage.exit_criteria and stage.owner_label
        assert stage.duration_basis == "workdays" and isinstance(stage.duration_days, int) and stage.duration_days > 0
        assert len(stage.step_templates) >= 3 and all(s.weight is None for s in stage.step_templates)
        names = [s.name for s in stage.step_templates]
        assert len(set(names)) == len(names)
    assert [k for k, s in stages.items() if s.reviewer_label] == ["verify"]  # the reviewer sits on stage 7
    assert stages["verify"].reviewer_label == "בודק"


def test_the_experiment_workflow_transitions_loops_and_gate(session):
    conn = session.conn
    described = workflow(conn, "experiments")
    triples = {(tr.from_key, tr.to_key, tr.kind) for tr in described.transitions}
    assert triples == EXPERIMENT_TRANSITIONS and len(described.transitions) == len(EXPERIMENT_TRANSITIONS)
    reasons = {(tr.from_key, tr.to_key, tr.kind): tr.requires_reason for tr in described.transitions}
    assert reasons[("verify", "execute", "rework")] and reasons[("verify", "design", "rework")]
    assert reasons[("summarize", "verify", "reopen")] and not reasons[("goal", "design", "advance")]
    gates = [(s.stage_key, g) for s in described.stages for g in s.gates]
    assert len(gates) == 1  # the one approval the spec names: the review of the results, leaving stage 7
    stage_key, gate = gates[0]
    assert (stage_key, gate.kind, gate.applies_on, gate.allow_override, gate.approver_label) == (
        "verify", "approval", "exit", True, "בודק")
    assert "סיבה מתועדת" in gate.description


def test_the_experiment_workflow_requires_fields_only_where_a_stage_needs_them(session):
    conn = session.conn
    described = workflow(conn, "experiments")
    type_id = seed.builtin_row(conn, "work_type", "experiments")["id"]
    required = {s.stage_key: sorted(f.field_key for f in s.required_fields) for s in described.stages}
    assert required == {
        "goal": ["acceptance_criteria", "objective", "research_question"],
        "design": ["objective", "protocol_version", "research_question"],
        "prepare": [], "calibrate": [],
        "execute": ["operator", "run_date"],
        "analyze": [],
        "verify": ["results"],
        "summarize": ["conclusions", "outcome"],
    }
    assert {f.work_type_id for s in described.stages for f in s.required_fields} == {type_id}
    assert not any(f.unavailable for s in described.stages for f in s.required_fields)


def test_the_experiment_workflow_deliverables_are_the_evidence_of_the_spec(session):
    described = workflow(session.conn, "experiments")
    got = {s.stage_key: [(d.name, d.required) for d in s.deliverables] for s in described.stages if s.deliverables}
    assert got == {
        "design": [("פרוטוקול הניסוי", True)],
        "execute": [("נתונים גולמיים", True)],
        "analyze": [("נתונים מעובדים", False), ("ניתוח", True)],
        "summarize": [("דוח", True)],
    }
    assert all(d.description for s in described.stages for d in s.deliverables)


def test_the_lifecycle_has_the_seven_stages_of_the_spec(session):
    described = workflow(session.conn, "lifecycle7")
    assert [(s.stage_key, s.name) for s in described.stages] == list(LIFECYCLE_STAGES)
    stages = {s.stage_key: s for s in described.stages}
    assert {k for k, s in stages.items() if s.is_optional} == {"market", "tender", "contract"}  # stages 2, 3, 5
    assert [k for k, s in stages.items() if s.is_initial] == ["discovery"]
    assert [k for k, s in stages.items() if s.is_terminal] == ["launch"]
    for stage in described.stages:
        assert stage.description and stage.entry_criteria and stage.exit_criteria and stage.owner_label
        assert len(stage.step_templates) >= 4 and stage.deliverables
        assert stage.duration_days is None  # no invented forecast: a lifecycle has no generic duration
        assert not stage.required_fields and not stage.reviewer_label


def test_the_lifecycle_has_approval_gates_only_where_the_spec_names_an_approval(session):
    described = workflow(session.conn, "lifecycle7")
    gates = {s.stage_key: g for s in described.stages for g in s.gates}
    assert sorted(gates) == ["discovery", "launch", "tender", "trials"]  # internal approval, vendor choice, go/no-go, closure
    assert len([g for s in described.stages for g in s.gates]) == 4
    for gate in gates.values():
        # a human decision: nothing is approved by the system and no gate can be bypassed in the shipped template
        assert (gate.kind, gate.applies_on, gate.allow_override) == ("approval", "exit", False)
        assert gate.approver_label and gate.description
    assert gates["tender"].name == "החלטת בחירת ספק" and "אדם" in gates["tender"].description
    assert gates["launch"].name == "אישור סגירה" and "ארכיון" in gates["launch"].description


def test_the_lifecycle_transitions_skip_only_optional_stages_and_loop_for_rework(session):
    described = workflow(session.conn, "lifecycle7")
    triples = {(tr.from_key, tr.to_key, tr.kind) for tr in described.transitions}
    assert triples == LIFECYCLE_TRANSITIONS and len(described.transitions) == len(LIFECYCLE_TRANSITIONS)
    order = [s.stage_key for s in described.stages]
    optional = {s.stage_key for s in described.stages if s.is_optional}
    for source, target, kind in triples:
        if kind == "skip":
            assert set(order[order.index(source) + 1 : order.index(target)]) <= optional, (source, target)
    assert ("trials", "tender", "rework") in triples  # 4 back to 3
    assert ("delivery", "delivery", "rework") in triples  # stage 6 repeats
    assert all(tr.label for tr in described.transitions if tr.kind != "advance")


def test_the_lifecycle_lists_every_artefact_of_the_spec(session):
    described = workflow(session.conn, "lifecycle7")
    got = {s.stage_key: [d.name for d in s.deliverables] for s in described.stages}
    assert got == LIFECYCLE_DELIVERABLES
    required = {d.name for s in described.stages for d in s.deliverables if d.required}
    assert "הצדקה עסקית ואמנת פרויקט" in required and "נימוק לבחירת הספק" in required
    assert len(required) < sum(len(v) for v in LIFECYCLE_DELIVERABLES.values()) / 2  # not a mandatory paper chase
    everything = " ".join(
        f"{d.name} {d.description}" for s in described.stages for d in s.deliverables
    )
    for acronym in ACRONYMS:
        assert re.search(rf"\b{acronym}\b", everything), acronym


def test_every_acronym_in_a_deliverable_name_is_explained_in_hebrew(session):
    described = workflow(session.conn, "lifecycle7")
    for stage in described.stages:
        for deliverable in stage.deliverables:
            for acronym in re.findall(r"[A-Za-z]+", deliverable.name):
                assert acronym in ACRONYMS, deliverable.name
                assert acronym in deliverable.description, (deliverable.name, acronym)
                assert re.search(r"[א-ת]{3,}", deliverable.description)


def test_rfd_discussion_and_rfd_demo_are_told_apart(session):
    described = workflow(session.conn, "lifecycle7")
    by_name = {d.name: d for s in described.stages for d in s.deliverables}
    discussion = by_name["דיון בארכיטקטורה והערות (RFD/RFC)"]
    demo = by_name["בקשה להדגמה (RFD)"]
    assert "בקשה לדיון" in discussion.description and "ולא בקשת הדגמה" in discussion.description
    assert "בקשה להדגמה" in demo.description and "אין זו בקשת הדיון" in demo.description


def test_the_lifecycle_description_promises_nothing_automatic_and_names_what_is_deferred(session):
    conn = session.conn
    info = wd.get_definition(conn, seed.builtin_row(conn, "workflow", "lifecycle7")["id"])
    text = info.description
    for phrase in ("אינה פונה לספקים", "אינה חושפת מידע", "אינה חותמת", "אינה מאשרת דבר באופן אוטומטי",
                   "אינה טוענת לתוקף משפטי", "נדחה לשלב מאוחר יותר", "מטריצת החלטה משוקללת", "לא תהליך חובה"):
        assert phrase in text, phrase
    market = {s.stage_key: s for s in wd.describe_version(conn, info.published_version_id).stages}["market"]
    assert "פעולה ידנית" in market.description and "אינה פונה לספקים" in market.description


def test_stage_keys_are_unique_stable_and_identical_in_every_workspace(make_workspace):
    seen = []
    for _ in range(2):
        s = ws.open_workspace(make_workspace(), read_only=True, actor="בודק")
        try:
            seen.append({k: workflow(s.conn, k).stage_keys() for k in seed.TEMPLATE_STEMS})
        finally:
            s.close()
    assert seen[0] == seen[1]
    assert seen[0]["experiments"] == tuple(k for k, _ in EXPERIMENT_STAGES)
    assert seen[0]["lifecycle7"] == tuple(k for k, _ in LIFECYCLE_STAGES)
    for keys in seen[0].values():
        assert len(set(keys)) == len(keys) and all(wd.STAGE_KEY_RE.fullmatch(k) for k in keys)


# ================================================================================================ 2. template files

TECHNICAL_KEYS = {"format", "key", "kind", "applies_on", "duration_basis", "color", "from", "to"}


def user_texts(node, key: str = "") -> list[str]:
    """Every string of a template (or of seed data) that a user can read; technical values are skipped."""
    if isinstance(node, str):
        return [] if key in TECHNICAL_KEYS else [node]
    if isinstance(node, dict):
        return [s for k, v in node.items() for s in user_texts(v, k)]
    if isinstance(node, (list, tuple)):
        return [s for v in node for s in user_texts(v, key)]
    return []


def seed_data_texts() -> list[str]:
    texts: list[str] = [name for _, name, _ in seed_data.CATEGORIES + seed_data.PRIORITIES + seed_data.STATUS_LABELS]
    technical = ("key", "template", "icon", "color", "category_key")
    for spec in seed_data.WORK_TYPES:
        data = {k: v for k, v in dataclasses.asdict(spec).items() if k not in technical}
        for field in data["fields"]:
            for name in ("key", "data_type", "rules"):
                field.pop(name)
            for choice in field["choices"]:
                del choice["key"], choice["color"]
        texts += user_texts(data)
    return texts


def test_every_seeded_text_is_hebrew_without_unapproved_latin():
    texts = sorted(set(seed_data_texts() + [s for stem in seed.TEMPLATE_STEMS for s in user_texts(seed.load_template(stem))]))
    assert len(texts) > 300  # the check really looked at the shipped texts
    bad_bidi = {"\u200e", "\u200f", "\u2066", "\u2067", "\u2068", "\u2069"}
    for text in texts:
        assert re.search(r"[א-ת]", text), f"no Hebrew in {text!r}"
        for token in re.findall(r"[A-Za-z][A-Za-z0-9]*", text):
            assert token in LATIN_ALLOWLIST, f"unapproved Latin text {token!r} in {text!r}"
        assert wd.text_problem(text, multiline=True) is None, text  # no control/bidi characters, nothing path-like
        assert text == text.strip() and not set(text) & bad_bidi, text


def test_the_catalog_part_has_only_hebrew_messages_and_the_audit_labels():
    keys = [k for k in STRINGS if k.startswith("seed.") or k in ("error.seed_template",)]
    assert {"seed.actor", "seed.version_note", "error.seed_template"} <= set(keys)
    assert {"audit.op.defaults_seeded", "audit.op.defaults_restored"} <= set(STRINGS)
    for key in (*keys, "audit.op.defaults_seeded", "audit.op.defaults_restored"):
        assert re.search(r"[א-ת]", STRINGS[key]), key
    for kind in seed.KINDS:
        assert f"seed.kind.{kind}" in STRINGS


@pytest.mark.parametrize("stem", seed.TEMPLATE_STEMS)
def test_template_files_validate_and_are_canonical(session, stem):
    """The file is exactly what the application would export: import then export gives the file back."""
    path = seed.template_path(stem)
    assert path.parent == app_paths.templates_dir() and path.name == f"{stem}.yaml" and path.is_file()
    data = wio.read_template_file(path)
    summary = wio.validate_template(data)
    assert summary.name and summary.stage_names and summary.transition_count > 0
    conn = session.conn
    exported = wio.export_definition(conn, seed.builtin_row(conn, "workflow", stem)["id"])
    assert exported == data
    text = path.read_text(encoding="utf-8")
    body = "".join(line for line in text.splitlines(keepends=True) if not line.startswith("#"))
    assert body == wio.dump_yaml(exported)
    assert "folder subtemplates" in text and "Phase 3" in text  # the documented hook, nothing invented


@pytest.mark.parametrize("stem", seed.TEMPLATE_STEMS)
def test_template_files_import_again_through_the_user_path_and_export_identically(session, stem):
    data = seed.load_template(stem)
    result = wio.import_definition(session, data, on_duplicate="suffix")
    assert result.renamed and result.missing_fields == ()
    copied = wio.export_definition(session.conn, result.definition_id)
    assert copied["name"] != data["name"]
    assert {**copied, "name": data["name"]} == data  # equal modulo the name (the copy is a new, unpublished draft)
    assert not wd.get_definition(session.conn, result.definition_id).is_builtin


@pytest.mark.parametrize("stem", seed.TEMPLATE_STEMS)
def test_template_files_contain_no_executable_content(stem):
    raw = seed.template_path(stem).read_bytes()
    text = raw.decode("utf-8")
    assert "!!" not in text and "<<" not in text and "&" not in text.replace("&amp;", "")
    events = list(yaml.parse(text, Loader=yaml.SafeLoader))
    scalars = [e for e in events if isinstance(e, yaml.ScalarEvent)]
    assert scalars and not any(isinstance(e, yaml.AliasEvent) for e in events)
    assert all(getattr(e, "anchor", None) is None and getattr(e, "tag", None) is None for e in events)
    assert sum(isinstance(e, yaml.DocumentStartEvent) for e in events) == 1
    assert len(raw) < 100_000 and "\r" not in text


def test_yaml_is_loaded_only_with_safe_load(monkeypatch, make_workspace):
    calls = []
    real_safe, real_load = yaml.safe_load, yaml.load

    def counting(*args, **kwargs):
        calls.append(1)
        return real_safe(*args, **kwargs)

    def load_with_safe_loader_only(stream, Loader=None):  # noqa: N803 - mirrors the PyYAML signature
        assert Loader is yaml.SafeLoader, "yaml.load may only run with the safe loader"
        return real_load(stream, Loader)

    def forbidden(name):
        def refuse(*args, **kwargs):
            raise AssertionError(f"yaml.{name} must never be used")

        return refuse

    monkeypatch.setattr(yaml, "safe_load", counting)
    monkeypatch.setattr(yaml, "load", load_with_safe_loader_only)  # safe_load itself goes through load()
    for name in ("load_all", "unsafe_load", "unsafe_load_all", "full_load", "full_load_all"):
        monkeypatch.setattr(yaml, name, forbidden(name))
    make_workspace()
    assert len(calls) == len(seed.TEMPLATE_STEMS)  # one safe_load per template, nothing else parses YAML


def test_the_seed_modules_never_touch_yaml_themselves():
    root = Path(seed.__file__).parent
    for name in ("seed.py", "seed_data.py"):
        tree = ast.parse((root / name).read_text(encoding="utf-8"))
        imported = {a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
        imported |= {n.module.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module}
        assert "yaml" not in imported, name  # all YAML goes through workflow_io (its scan + safe_load)


def test_a_damaged_template_aborts_workspace_creation_and_leaves_no_database(monkeypatch, tmp_path, ws_dir):
    bundled = tmp_path / "templates"
    bundled.mkdir()
    (bundled / "experiments.yaml").write_text(
        "format: researchmanager.workflow\nname: !!python/object/apply:os.system [echo]\n", encoding="utf-8"
    )
    (bundled / "lifecycle7.yaml").write_bytes(seed.template_path("lifecycle7").read_bytes())
    monkeypatch.setattr(app_paths, "templates_dir", lambda: bundled)
    with pytest.raises(RMError) as info:
        ws.create_workspace(ws_dir / "x.rmdb", "בדיקה", actor="tester")
    assert info.value.code == "seed_template"
    message = info.value.user_message()
    assert "experiments.yaml" in message and re.search(r"[א-ת]", message) and "{" not in message
    assert list(ws_dir.iterdir()) == []  # neither the database nor its temporary file


def test_a_missing_template_is_a_broken_installation_not_a_crash(monkeypatch, tmp_path, ws_dir):
    monkeypatch.setattr(app_paths, "templates_dir", lambda: tmp_path / "nothing_here")
    with pytest.raises(RMError) as info:
        ws.create_workspace(ws_dir / "x.rmdb", "בדיקה", actor="tester")
    assert info.value.code == "seed_template" and list(ws_dir.iterdir()) == []


# ================================================================================================ 3. idempotence, atomicity


def test_apply_defaults_twice_changes_nothing(session):
    conn = session.conn
    before = snapshot(conn)
    seed.apply_defaults(conn)
    seed.apply_defaults(conn)
    assert snapshot(conn) == before
    assert seed.stored_seed_version(conn) == seed.SEED_VERSION


def test_without_the_guard_a_second_run_still_finds_everything_by_uid(session):
    conn = session.conn
    conn.execute("DELETE FROM workspace_setting WHERE key = ?", (seed.SETTING_KEY,))
    assert seed.stored_seed_version(conn) == 0
    before = snapshot(conn, skip=("workspace_setting",))
    seed.apply_defaults(conn)
    assert snapshot(conn, skip=("workspace_setting",)) == before  # no row, no audit entry
    assert seed.stored_seed_version(conn) == seed.SEED_VERSION


def test_the_guard_keeps_a_deleted_builtin_deleted_until_the_user_restores_it(session):
    conn = session.conn
    uid = seed.builtin_uid("category", "meetings")
    conn.execute("DELETE FROM category WHERE uid = ?", (uid,))  # the services only archive; this is raw SQL
    seed.apply_defaults(conn)
    assert conn.execute("SELECT 1 FROM category WHERE uid = ?", (uid,)).fetchone() is None


def test_a_failure_inside_the_seed_leaves_no_database(monkeypatch, ws_dir):
    def boom(*args, **kwargs):
        raise RuntimeError("seed exploded")

    monkeypatch.setattr(wd, "publish_draft", boom)
    with pytest.raises(RuntimeError, match="seed exploded"):
        ws.create_workspace(ws_dir / "x.rmdb", "בדיקה", actor="tester")
    assert list(ws_dir.iterdir()) == []


def test_a_database_error_inside_the_seed_is_reported_and_leaves_no_database(monkeypatch, ws_dir):
    def boom(*args, **kwargs):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(cls, "create_priority", boom)
    with pytest.raises(WorkspaceError) as info:
        ws.create_workspace(ws_dir / "x.rmdb", "בדיקה", actor="tester")
    assert info.value.code == "io" and list(ws_dir.iterdir()) == []


@pytest.mark.parametrize("outer", [True, False])
def test_a_failing_seed_rolls_back_everything_it_wrote(monkeypatch, make_workspace, outer):
    s = ws.open_workspace(make_workspace(seed=None), read_only=False, actor="בודק")
    try:
        conn = s.conn
        before = snapshot(conn)
        real = wd.publish_draft
        published = []

        def fail_on_the_second(*args, **kwargs):
            if published:
                raise RuntimeError("second template fails")
            published.append(real(*args, **kwargs))
            return published[0]

        monkeypatch.setattr(wd, "publish_draft", fail_on_the_second)
        if outer:  # as in create_workspace / the migration finalizer: a savepoint inside the caller's transaction
            with tx(conn):
                with pytest.raises(RuntimeError):
                    seed.apply_defaults(conn)
                assert snapshot(conn) == before  # rolled back to the savepoint, the caller's transaction is alive
        else:
            with pytest.raises(RuntimeError):
                seed.apply_defaults(conn)
        assert snapshot(conn) == before and not conn.in_transaction
        assert seed.stored_seed_version(conn) == 0
        monkeypatch.setattr(wd, "publish_draft", real)
        seed.apply_defaults(conn)  # and the seed can still be applied afterwards
        assert count(conn, "category") == 13
    finally:
        s.close()


def test_the_seed_session_offers_exactly_what_the_services_use():
    conn = sqlite3.connect(":memory:")
    helper = seed.SeedSession(conn)
    assert helper.conn is conn and helper.read_only is False and helper.actor == t("seed.actor")
    assert helper.require_writable() is None
    helper.record("category", 1, "category_created", {"name": (None, "x")}, "r")
    assert helper.operations == 1
    conn.close()


# ================================================================================================ opening


def test_a_fresh_workspace_opens_read_write_and_read_only_and_is_consistent(make_workspace, ws_dir):
    path = make_workspace()
    listing = None
    for read_only in (False, True):
        s = ws.open_workspace(path, read_only=read_only, actor="בודק")
        try:
            assert s.read_only is read_only
            assert s.conn.execute("PRAGMA integrity_check").fetchall()[0][0] == "ok"
            assert s.conn.execute("PRAGMA foreign_key_check").fetchall() == []
            assert count(s.conn, "category") == 13 and count(s.conn, "workflow_definition") == 2
        finally:
            s.close()
        if listing is None:  # whatever the read-write open leaves (its lock) is the baseline: read-only adds nothing
            listing = sorted(p.name for p in ws_dir.iterdir())
    assert sorted(p.name for p in ws_dir.iterdir()) == listing
    inspection = ws.inspect_workspace(path)
    assert inspection.verdict is ws.Verdict.OK


def test_a_workspace_created_without_a_seed_has_no_defaults_and_no_guard(bare_session):
    conn = bare_session.conn
    assert count(conn, "category") == 0 and count(conn, "work_type") == 0 and count(conn, "workflow_definition") == 0
    assert seed.stored_seed_version(conn) == 0


# ================================================================================================ 4. restore


def test_restore_changes_nothing_when_everything_is_there(session):
    before = snapshot(session.conn)
    report = seed.restore_builtin_templates(session)
    assert report == seed.RestoreReport() and not report.changed
    assert report.lines() == [t("seed.restore.nothing")]
    assert snapshot(session.conn) == before  # not even an audit row


def test_restore_leaves_everything_the_user_edited_renamed_or_archived_exactly_as_it_is(session):
    conn = session.conn
    category = seed.builtin_row(conn, "category", "other")
    cls.update_category(session, category["id"], {"name": "שונות", "color": "#112233"})
    cls.create_category(session, "אחר")  # the user's own category now holds the shipped name
    cls.archive_priority(session, seed.builtin_row(conn, "priority", "low")["id"])
    cls.update_status_label(session, seed.builtin_row(conn, "status", "completed")["id"], {"name": "סיום"})
    cls.archive_category(session, seed.builtin_row(conn, "category", "personal")["id"])
    experiments = seed.builtin_row(conn, "work_type", "experiments")
    wt.update_work_type(session, experiments["id"], name="ניסויי מעבדה", color="#123456")
    wt.update_field(session, wt.describe_fields(conn, experiments["id"])[1].id, label="השאלה")
    wt.set_default_workflow(session, experiments["id"], None)
    wt.archive_work_type(session, seed.builtin_row(conn, "work_type", "lifecycle7")["id"])
    wd.rename_definition(session, seed.builtin_row(conn, "workflow", "experiments")["id"], "תהליך ניסוי")
    wd.archive_definition(session, seed.builtin_row(conn, "workflow", "lifecycle7")["id"])

    before = snapshot(conn)
    report = seed.restore_builtin_templates(session)
    assert report == seed.RestoreReport()  # renamed, recoloured, archived, unlinked: all of them still "there"
    assert snapshot(conn) == before
    assert count(conn, "category") == 14 and count(conn, "work_type") == 2 and count(conn, "workflow_definition") == 2
    assert seed.builtin_row(conn, "category", "other")["name"] == "שונות"  # matched by key, not by the name "אחר"
    assert seed.builtin_row(conn, "work_type", "experiments")["default_workflow_id"] is None  # unlinking is kept


def test_restore_readds_a_missing_builtin_class_row_and_nothing_else(session):
    conn = session.conn
    uid = seed.builtin_uid("category", "meetings")
    conn.execute("DELETE FROM category WHERE uid = ?", (uid,))  # raw SQL: the services only archive
    others = {r["uid"]: tuple(r) for r in cls.list_categories(conn)}
    ops_before = len(audit_ops(conn))
    report = seed.restore_builtin_templates(session)
    assert report.added == (seed.SeedItem("category", "meetings", "פגישות"),) and report.skipped == ()
    assert report.lines() == [t("seed.restore.added", kind=t("seed.kind.category"), name="פגישות")]
    restored = seed.builtin_row(conn, "category", "meetings")
    assert restored["name"] == "פגישות" and restored["archived_at"] is None
    assert {u: row for u, row in ((r["uid"], tuple(r)) for r in cls.list_categories(conn)) if u in others} == others
    assert count(conn, "category") == 13
    new_ops = audit_ops(conn)[ops_before:]
    assert new_ops[-1] == "defaults_restored" and "category_created" in new_ops  # a user action, audited
    assert seed.restore_builtin_templates(session) == seed.RestoreReport()  # and the second run adds nothing


def test_restore_never_steals_the_default_status_label_of_a_state(session):
    conn = session.conn
    conn.execute("DELETE FROM status_label WHERE uid = ?", (seed.builtin_uid("status", "blocked"),))
    mine = cls.create_status_label(session, "תקוע", "blocked")  # the first label of its state: becomes the default
    report = seed.restore_builtin_templates(session)
    assert [i.key for i in report.added] == ["blocked"]
    assert cls.default_status_label(conn, "blocked")["id"] == mine
    assert seed.builtin_row(conn, "status", "blocked")["is_default"] == 0


def test_restore_makes_a_missing_status_label_the_default_when_its_state_has_none(session):
    conn = session.conn
    conn.execute("DELETE FROM status_label WHERE uid = ?", (seed.builtin_uid("status", "waiting"),))
    seed.restore_builtin_templates(session)
    row = cls.default_status_label(conn, "waiting")
    assert row["name"] == "בהמתנה" and row["uid"] == seed.builtin_uid("status", "waiting")


def test_restore_does_not_force_a_name_the_user_has_taken(session):
    conn = session.conn
    conn.execute("DELETE FROM category WHERE uid = ?", (seed.builtin_uid("category", "personal"),))
    mine = cls.create_category(session, "אישי")  # a live row of the user holds the name
    before = snapshot(conn)
    report = seed.restore_builtin_templates(session)
    assert report.added == () and not report.changed
    assert report.skipped == (seed.SeedItem("category", "personal", "אישי", "name_taken"),)
    lines = report.lines()
    assert len(lines) == 1 and "אישי" in lines[0] and t("seed.skip.name_taken") in lines[0]
    assert snapshot(conn) == before and label_of(conn, "category", mine) == "אישי"


def test_restore_adds_missing_types_and_workflows_around_existing_classification(bare_session):
    session = bare_session
    conn = session.conn
    partial_state(session, "classification")
    before_classification = snapshot(conn)["category"]
    report = seed.restore_builtin_templates(session)
    assert sorted((i.kind, i.key) for i in report.added) == [
        ("work_type", "experiments"), ("work_type", "lifecycle7"), ("workflow", "experiments"),
        ("workflow", "lifecycle7"),
    ]
    assert snapshot(conn)["category"] == before_classification  # classification was not touched
    experiments = seed.builtin_row(conn, "work_type", "experiments")
    assert experiments["default_workflow_id"] == seed.builtin_row(conn, "workflow", "experiments")["id"]
    assert label_of(conn, "category", experiments["default_category_id"]) == "ניסויים"
    assert audit_ops(conn).count("defaults_restored") == 1
    assert seed.stored_seed_version(conn) == seed.SEED_VERSION
    assert wd.validate_draft(conn, workflow(conn, "experiments").version.id) == []


def test_restore_finds_a_renamed_work_type_by_key_and_points_the_template_at_it(bare_session):
    session = bare_session
    conn = session.conn
    partial_state(session, "classification", "experiments_type")
    experiments = seed.builtin_row(conn, "work_type", "experiments")
    wt.update_work_type(session, experiments["id"], name="ניסויי מעבדה")
    report = seed.restore_builtin_templates(session)
    assert [(i.kind, i.key) for i in report.added] == [("workflow", "experiments"), ("work_type", "lifecycle7"),
                                                       ("workflow", "lifecycle7")]
    described = workflow(conn, "experiments")
    fields = {f.field_key: f for s in described.stages for f in s.required_fields}
    assert set(fields) == {"acceptance_criteria", "objective", "research_question", "protocol_version", "operator",
                           "run_date", "results", "conclusions", "outcome"}
    assert {f.work_type_name for f in fields.values()} == {"ניסויי מעבדה"}
    assert count(conn, "work_type") == 2  # no second "ניהול ניסויים" was created
    assert seed.builtin_row(conn, "work_type", "experiments")["default_workflow_id"] is not None


def test_restore_skips_a_workflow_whose_work_type_is_archived(bare_session):
    session = bare_session
    conn = session.conn
    partial_state(session, "classification", "experiments_type")
    wt.archive_work_type(session, seed.builtin_row(conn, "work_type", "experiments")["id"])
    report = seed.restore_builtin_templates(session)
    assert seed.SeedItem("workflow", "experiments", "ניהול ניסויים", "dependency_missing") in report.skipped
    assert seed.builtin_row(conn, "workflow", "experiments") is None
    assert count(conn, "workflow_definition") == 1 and count(conn, "workflow_version") == 1  # nothing half-imported
    assert seed.builtin_row(conn, "workflow", "lifecycle7") is not None  # the other template is unaffected
    assert t("seed.skip.dependency_missing") in " ".join(report.lines())


def test_restore_skips_a_workflow_whose_name_the_user_holds(bare_session):
    session = bare_session
    conn = session.conn
    partial_state(session, "classification")
    mine = wd.create_definition(session, "מחזור חיי פרויקט")
    report = seed.restore_builtin_templates(session)
    assert seed.SeedItem("workflow", "lifecycle7", "מחזור חיי פרויקט", "name_taken") in report.skipped
    assert seed.builtin_row(conn, "workflow", "lifecycle7") is None
    assert wd.get_definition(conn, mine).draft_version_id is not None and not wd.get_definition(conn, mine).is_builtin
    assert seed.builtin_row(conn, "work_type", "lifecycle7")["default_workflow_id"] is None  # nothing to link


def test_restore_refuses_a_read_only_session_and_writes_nothing(ro_session):
    before = snapshot(ro_session.conn)
    with pytest.raises(ReadOnlyWorkspace):
        seed.restore_builtin_templates(ro_session)
    assert snapshot(ro_session.conn) == before


# ================================================================================================ 5. identity and the rest


def test_builtin_uids_are_deterministic_distinct_and_shaped_like_every_other_uid():
    uids = {(kind, key): seed.builtin_uid(kind, key) for kind in seed.KINDS for key in ("a", "b")}
    assert len(set(uids.values())) == len(uids)
    assert all(re.fullmatch(r"[0-9a-f]{32}", u) for u in uids.values())
    assert uids[("category", "a")] == seed.builtin_uid("category", "a")
    with pytest.raises(KeyError):
        seed.builtin_uid("nonsense", "a")


def test_every_declared_builtin_has_its_row_and_user_rows_have_no_builtin_identity(session):
    conn = session.conn
    declared = (
        [("category", k, n) for k, n, _ in seed_data.CATEGORIES]
        + [("priority", k, n) for k, n, _ in seed_data.PRIORITIES]
        + [("status", k, n) for k, n, _ in seed_data.STATUS_LABELS]
        + [("work_type", s.key, s.name) for s in seed_data.WORK_TYPES]
        + [("workflow", s.key, s.name) for s in seed_data.WORK_TYPES]
    )
    for kind, key, name in declared:
        row = seed.builtin_row(conn, kind, key)
        assert row is not None and row["name"] == name, (kind, key)
    mine = wt.create_work_type(session, "סוג שלי")
    assert conn.execute("SELECT is_builtin FROM work_type WHERE id = ?", (mine,)).fetchone()[0] == 0
    assert mine not in {seed.builtin_row(conn, "work_type", k)["id"] for k in ("experiments", "lifecycle7")}


def test_applying_defaults_to_a_workspace_that_already_has_rows_of_the_user_never_fails_or_overwrites(bare_session):
    session = bare_session
    conn = session.conn
    mine_category = cls.create_category(session, "אחר")
    mine_priority = cls.create_priority(session, "דחוף")
    mine_type = wt.create_work_type(session, "ניהול ניסויים", applies_task=True)
    mine_definition = wd.create_definition(session, "מחזור חיי פרויקט")
    seed.apply_defaults(conn)  # the migration path: must not raise although the shipped names are taken
    assert seed.stored_seed_version(conn) == seed.SEED_VERSION
    assert label_of(conn, "category", mine_category) == "אחר" and count(conn, "category") == 13  # 12 + the user's
    assert label_of(conn, "priority_level", mine_priority) == "דחוף" and count(conn, "priority_level") == 4
    assert seed.builtin_row(conn, "category", "other") is None and seed.builtin_row(conn, "priority", "urgent") is None
    assert seed.builtin_row(conn, "work_type", "experiments") is None
    assert seed.builtin_row(conn, "workflow", "experiments") is None  # its type is the user's, not ours
    assert conn.execute("SELECT is_builtin FROM work_type WHERE id = ?", (mine_type,)).fetchone()[0] == 0
    assert wd.get_definition(conn, mine_definition).draft_version_id is not None  # untouched draft
    assert seed.builtin_row(conn, "work_type", "lifecycle7") is not None
    assert seed.builtin_row(conn, "workflow", "lifecycle7") is None  # the name is the user's
    assert audit_ops(conn).count("defaults_seeded") == 1  # something was added, so it is recorded once


@pytest.fixture
def v1_path(ws_dir, monkeypatch):
    """A real schema-v1 workspace (no work tables, no defaults), made by the application of the past."""
    real = list(mig.MIGRATIONS)
    monkeypatch.setattr(mig, "MIGRATIONS", [m0001_core])
    mig.expected_fingerprint.cache_clear()
    path = ws_dir / "old.rmdb"
    ws.create_workspace(path, "סביבה ישנה", actor="t", seed=None)
    monkeypatch.setattr(mig, "MIGRATIONS", real)
    mig.expected_fingerprint.cache_clear()
    yield path
    mig.expected_fingerprint.cache_clear()


def test_the_migration_finalizer_seeds_an_old_workspace_exactly_once(v1_path):
    s = ws.open_workspace(v1_path, read_only=False, actor="בודק", allow_migration=True)
    try:
        conn = s.conn
        assert count(conn, "category") == 13 and count(conn, "priority_level") == 4
        assert count(conn, "status_label") == 7 and count(conn, "work_type") == 2
        assert count(conn, "workflow_definition") == 2 and seed.stored_seed_version(conn) == 1
        ops = audit_ops(conn)
        assert ops.count("defaults_seeded") == 1 and ops.count("workspace_migrated") == 1
        assert conn.execute("PRAGMA integrity_check").fetchall()[0][0] == "ok"
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        assert wd.validate_draft(conn, workflow(conn, "lifecycle7").version.id) == []
    finally:
        s.close()
    again = ws.open_workspace(v1_path, read_only=False, actor="בודק", allow_migration=True)  # nothing pending now
    try:
        assert count(again.conn, "category") == 13 and audit_ops(again.conn).count("defaults_seeded") == 1
    finally:
        again.close()


def test_a_failing_seed_rolls_the_whole_upgrade_back_and_the_next_open_retries(v1_path, monkeypatch):
    real = wd.publish_draft

    def boom(*args, **kwargs):
        raise RuntimeError("seed exploded during the upgrade")

    monkeypatch.setattr(wd, "publish_draft", boom)
    with pytest.raises(WorkspaceError) as info:
        ws.open_workspace(v1_path, read_only=False, actor="בודק", allow_migration=True)
    assert info.value.code == "migration_failed"
    conn = connect(v1_path, "ro")
    try:
        assert mig.current_version(conn) == 1  # still the old version: no half-seeded, half-migrated file
        assert table_names(conn) == ["audit_log", "meta", "schema_migration", "workspace_setting"]
    finally:
        conn.close()
    monkeypatch.setattr(wd, "publish_draft", real)
    s = ws.open_workspace(v1_path, read_only=False, actor="בודק", allow_migration=True)
    try:
        assert count(s.conn, "workflow_definition") == 2 and mig.current_version(s.conn) == mig.latest_version()
    finally:
        s.close()


def test_the_restore_report_lines_are_hebrew_and_formattable():
    report = seed.RestoreReport(
        added=(seed.SeedItem("workflow", "experiments", "ניהול ניסויים"),),
        skipped=(seed.SeedItem("status", "waiting", "בהמתנה", "name_taken"),
                 seed.SeedItem("work_type", "lifecycle7", "מחזור חיי פרויקט", "dependency_missing")),
    )
    lines = report.lines()
    assert len(lines) == 3 and report.changed
    for line in lines:
        assert re.search(r"[א-ת]", line) and "{" not in line and not re.search(r"[A-Za-z]", line)


def test_seeding_cost_stays_far_below_three_seconds(make_workspace, ws_dir):
    started = time.perf_counter()
    ws.create_workspace(ws_dir / "timed.rmdb", "בדיקה", actor="tester")
    elapsed = time.perf_counter() - started
    assert elapsed < 3.0, f"creating a seeded workspace took {elapsed:.2f}s"
    s = ws.open_workspace(make_workspace(seed=None), read_only=False, actor="בודק")
    try:
        started = time.perf_counter()
        seed.apply_defaults(s.conn)
        assert time.perf_counter() - started < 3.0
    finally:
        s.close()


# ================================================================================================ 6. engine and upgrade


def test_a_stale_column_cache_from_an_older_schema_does_not_break_the_seed(make_workspace, monkeypatch):
    """``store`` remembers table columns per process. After a workspace of an older schema (no
    ``work_type.default_workflow_id``) was looked at, the upgrade of another one must still be able to seed."""
    s = ws.open_workspace(make_workspace(seed=None), read_only=False, actor="בודק")
    try:
        conn = s.conn
        monkeypatch.setitem(
            store._COLUMN_CACHE, "work_type", frozenset(c for c in store.columns(conn, "work_type") if c != "default_workflow_id")
        )
        assert "default_workflow_id" not in store.columns(conn, "work_type")  # the premise: the stale cache bites
        seed.apply_defaults(conn)
        assert seed.builtin_row(conn, "work_type", "experiments")["default_workflow_id"] is not None
        assert "default_workflow_id" in store.columns(conn, "work_type")
    finally:
        s.close()


def test_the_experiment_template_starts_a_task_with_all_its_steps_and_only_the_first_stage_active(session):
    from researchmanager.core import tasks
    from researchmanager.core import workflow as engine
    from researchmanager.core import workflow_runtime as runtime

    conn = session.conn
    experiments = seed.builtin_row(conn, "work_type", "experiments")
    task = tasks.create_task(session, "ניסוי לדוגמה", work_type_id=experiments["id"])  # needs the seeded status labels
    instance = runtime.start_instance(session, "task", task)
    summary = engine.instance_summary(conn, instance)
    expected = [("goal", "active")] + [(key, "pending") for key, _ in EXPERIMENT_STAGES[1:]]
    assert [(s.stage_key, s.status) for s in summary.stages] == expected
    templates = sum(len(s.step_templates) for s in workflow(conn, "experiments").stages)
    assert templates == 34
    assert conn.execute("SELECT COUNT(*) FROM step WHERE task_id = ?", (task,)).fetchone()[0] == templates
    assert [(o.kind, o.target.stage_key) for o in summary.next_transitions] == [("advance", "design")]


def test_the_lifecycle_template_starts_a_project_and_no_gate_opens_by_itself(session):
    from researchmanager.core import projects
    from researchmanager.core import workflow as engine
    from researchmanager.core import workflow_runtime as runtime

    conn = session.conn
    lifecycle = seed.builtin_row(conn, "work_type", "lifecycle7")
    project = projects.create_project(session, "פרויקט לדוגמה", work_type_id=lifecycle["id"])
    instance = runtime.start_instance(session, "project", project)
    summary = engine.instance_summary(conn, instance)
    expected = [("discovery", "active")] + [(key, "pending") for key, _ in LIFECYCLE_STAGES[1:]]
    assert [(s.stage_key, s.status) for s in summary.stages] == expected
    assert conn.execute("SELECT COUNT(*) FROM step").fetchone()[0] == 0  # step checklists belong to tasks
    unmet = {(o.kind, o.target.stage_key): {u.kind for u in o.unmet} for o in summary.next_transitions}
    assert set(unmet) == {("advance", "market"), ("skip", "tender"), ("skip", "trials")}
    assert all("gate" in kinds for kinds in unmet.values())  # the internal approval is a human decision
    assert count(conn, "gate_decision") == 0


# ================================================================================================ 7. review follow-up
# Where a restored row goes, names the user holds, the audit trail of a restore, and what ships in the bundle.

ROOT = Path(__file__).resolve().parents[1]


def raw_delete(conn: sqlite3.Connection, table: str, kind: str, key: str) -> None:
    """The services only archive classification rows; raw SQL is the only way a built-in can go missing."""
    conn.execute("DELETE FROM " + table + " WHERE uid = ?", (seed.builtin_uid(kind, key),))


def names_in_order(rows) -> list[str]:
    return [r["name"] for r in rows]


def test_several_missing_rows_return_each_at_its_place(session):
    conn = session.conn
    for key in ("research_dev", "development", "computation", "other"):
        raw_delete(conn, "category", "category", key)
    for key in ("urgent", "medium"):
        raw_delete(conn, "priority_level", "priority", key)
    for key in ("not_started", "completed", "cancelled"):
        raw_delete(conn, "status_label", "status", key)
    report = seed.restore_builtin_templates(session)
    assert len(report.added) == 9 and not report.skipped
    assert names_in_order(cls.list_categories(conn)) == list(CATEGORIES)
    assert names_in_order(cls.list_priorities(conn)) == list(PRIORITIES)
    assert [r["rank"] for r in cls.list_priorities(conn)] == [1, 2, 3, 4]
    assert names_in_order(cls.list_status_labels(conn)) == [n for n, _ in STATUS_LABELS]


def test_a_restored_row_goes_after_the_nearest_live_builtin_that_precedes_it_even_if_the_user_reordered(session):
    conn = session.conn
    management = seed.builtin_row(conn, "category", "management")["id"]
    order = [management] + [r["id"] for r in cls.list_categories(conn) if r["id"] != management]
    cls.reorder_categories(session, order)  # the user moved "ניהול" to the top
    raw_delete(conn, "category", "category", "documentation")
    seed.restore_builtin_templates(session)
    after = names_in_order(cls.list_categories(conn))
    assert after[:2] == ["ניהול", "תיעוד"]  # right behind the built-in that precedes it in the shipped list
    assert sorted(after) == sorted(CATEGORIES) and len(after) == 13


def test_a_restored_row_with_no_live_builtin_before_it_goes_before_the_next_one(session):
    conn = session.conn
    cls.create_category(session, "מעבדה")  # the user's own row, at the end
    for key in ("research_dev", "development"):
        raw_delete(conn, "category", "category", key)
    seed.restore_builtin_templates(session)
    assert names_in_order(cls.list_categories(conn)) == [*CATEGORIES, "מעבדה"]


def test_when_no_builtin_anchors_the_position_the_users_rows_are_never_pushed_aside(bare_session):
    """The user's own "urgent" must not end up below the shipped "low": built-ins that nothing anchors go last."""
    session, conn = bare_session, bare_session.conn
    mine_priority = cls.create_priority(session, "דחוף")
    mine_category = cls.create_category(session, "מעבדה")
    mine_status = cls.create_status_label(session, "תקוע", "blocked")
    rows = {t: tuple(conn.execute("SELECT * FROM " + t + " WHERE id = 1").fetchone())
            for t in ("priority_level", "category", "status_label")}
    seed.apply_defaults(conn)
    assert mine_priority == 1 and mine_category == 1 and mine_status == 1
    for table, row in rows.items():
        assert tuple(conn.execute("SELECT * FROM " + table + " WHERE id = 1").fetchone()) == row, table
    assert names_in_order(cls.list_priorities(conn)) == ["דחוף", "גבוהה", "בינונית", "נמוכה"]
    assert [r["rank"] for r in cls.list_priorities(conn)] == [1, 2, 3, 4]
    assert names_in_order(cls.list_categories(conn))[0] == "מעבדה"


def test_a_priority_restored_below_a_user_level_keeps_that_level_on_top(session):
    conn = session.conn
    cls.create_priority(session, "קריטי", rank=1)  # the user's level above every shipped one
    raw_delete(conn, "priority_level", "priority", "high")
    seed.restore_builtin_templates(session)
    rows = cls.list_priorities(conn)
    assert names_in_order(rows) == ["קריטי", "דחוף", "גבוהה", "בינונית", "נמוכה"]
    assert [r["rank"] for r in rows] == [1, 2, 3, 4, 5]


def hold_name_for_another_state(session, name: str, state: str) -> int:
    return cls.create_status_label(session, name, state)


def test_a_state_whose_shipped_label_name_is_taken_gets_a_label_with_a_name_that_tells_it_apart(bare_session):
    session, conn = bare_session, bare_session.conn
    hold_name_for_another_state(session, "הושלם", "cancelled")
    seed.apply_defaults(conn)
    row = seed.builtin_row(conn, "status", "completed")
    assert row["name"] == t("seed.status_fallback", name="הושלם") == "הושלם (מצב ביצוע)"
    assert row["semantic"] == "completed" and row["is_default"] == 1 and row["archived_at"] is None
    assert cls.default_status_label(conn, "completed")["id"] == row["id"]
    assert count(conn, "status_label") == 8  # the user's label and the seven of the seed
    assert seed.stored_seed_version(conn) == seed.SEED_VERSION


def test_the_fallback_name_is_numbered_when_it_is_taken_too(bare_session):
    session, conn = bare_session, bare_session.conn
    hold_name_for_another_state(session, "הושלם", "cancelled")
    hold_name_for_another_state(session, "הושלם (מצב ביצוע)", "blocked")
    seed.apply_defaults(conn)
    assert seed.builtin_row(conn, "status", "completed")["name"] == t("seed.status_fallback_n", name="הושלם", n=2)


def test_a_state_that_has_a_label_of_the_user_keeps_the_shipped_rule_and_reports_the_name(bare_session):
    session, conn = bare_session, bare_session.conn
    hold_name_for_another_state(session, "הושלם", "cancelled")
    hold_name_for_another_state(session, "סיום", "completed")  # the state is served: no second label is forced
    seed.apply_defaults(conn)
    assert seed.builtin_row(conn, "status", "completed") is None
    report = seed.restore_builtin_templates(session)
    assert report.skipped == (seed.SeedItem("status", "completed", "הושלם", "name_taken"),) and not report.added
    assert cls.default_status_label(conn, "completed")["name"] == "סיום"


def test_a_restored_fallback_label_is_reported_under_the_name_it_really_got(session):
    conn = session.conn
    raw_delete(conn, "status_label", "status", "completed")
    hold_name_for_another_state(session, "הושלם", "cancelled")
    report = seed.restore_builtin_templates(session)
    assert report.added == (seed.SeedItem("status", "completed", "הושלם (מצב ביצוע)"),)
    assert cls.default_status_label(conn, "completed")["name"] == "הושלם (מצב ביצוע)"
    assert report.lines() == [t("seed.restore.added", kind=t("seed.kind.status"), name="הושלם (מצב ביצוע)")]


@pytest.mark.parametrize("variant", ["ניהול ניסויים‏", "‏ניהול ניסויים", "ניהול‍ ניסויים", "  ניהול ניסויים "])
def test_a_work_type_that_looks_like_a_builtin_name_is_not_added_a_second_time(bare_session, variant):
    session, conn = bare_session, bare_session.conn
    mine = wt.create_work_type(session, variant, applies_task=True)
    seed.apply_defaults(conn)
    live = [cls.name_key(r[0]) for r in conn.execute("SELECT name FROM work_type WHERE archived_at IS NULL")]
    assert len(live) == len(set(live)) == 2  # the user's type and the lifecycle type
    assert seed.builtin_row(conn, "work_type", "experiments") is None
    assert seed.builtin_row(conn, "workflow", "experiments") is None  # it would depend on a type that is not ours
    report = seed.restore_builtin_templates(session)
    assert {(i.kind, i.key, i.reason) for i in report.skipped} == {
        ("work_type", "experiments", "name_taken"), ("workflow", "experiments", "dependency_missing"),
    }
    assert conn.execute("SELECT is_builtin FROM work_type WHERE id = ?", (mine,)).fetchone()[0] == 0


def test_an_archived_work_type_with_the_shipped_name_does_not_block_the_builtin(bare_session):
    session, conn = bare_session, bare_session.conn
    old = wt.create_work_type(session, "ניהול ניסויים", applies_task=True)
    wt.archive_work_type(session, old)
    seed.apply_defaults(conn)
    experiments = seed.builtin_row(conn, "work_type", "experiments")
    assert experiments is not None and experiments["id"] != old
    assert seed.builtin_row(conn, "workflow", "experiments")["id"] == experiments["default_workflow_id"]


def test_a_workflow_whose_builtin_type_is_archived_is_never_restored_even_without_required_fields(bare_session):
    session, conn = bare_session, bare_session.conn
    helper = seed.SeedSession(conn)
    spec = seed_data.WORK_TYPES[1]
    with tx(conn):
        seed._ensure_classification(helper)
        seed._ensure(helper, "work_type", spec.key, spec.name, partial(seed._create_work_type, helper, spec))
    wt.archive_work_type(session, seed.builtin_row(conn, "work_type", "lifecycle7")["id"])
    report = seed.restore_builtin_templates(session)
    assert seed.SeedItem("workflow", "lifecycle7", "מחזור חיי פרויקט", "dependency_missing") in report.skipped
    assert seed.builtin_row(conn, "workflow", "lifecycle7") is None
    assert count(conn, "workflow_definition") == 1  # only the experiments workflow


def test_a_template_that_resolved_to_fields_of_another_type_is_refused_and_imports_nothing(bare_session, monkeypatch):
    """The import resolves the template's work type BY NAME. Whatever it finds, the built-in workflow may only depend
    on the built-in type: a field of the user's type refuses the item and leaves nothing behind."""
    session, conn = bare_session, bare_session.conn
    partial_state(session, "classification", "experiments_type")
    mine = wt.create_work_type(session, "סוג של המשתמש", applies_task=True)
    theirs = {}
    for spec in seed_data.EXPERIMENT_FIELDS:
        field_id = wt.create_field(session, mine, spec.label, spec.data_type, key=spec.key, rules=spec.rules, unit=spec.unit)
        for choice in spec.choices:
            wt.add_choice(session, field_id, choice.label, key=choice.key)
        theirs[spec.key] = field_id
    monkeypatch.setattr(wio, "_resolve_field", lambda _conn, _type, key: theirs[key])
    before = snapshot(conn)
    report = seed.restore_builtin_templates(session)
    assert seed.SeedItem("workflow", "experiments", "ניהול ניסויים", "dependency_missing") in report.skipped
    assert seed.builtin_row(conn, "workflow", "experiments") is None
    assert conn.execute("SELECT COUNT(*) FROM stage_required_field").fetchone()[0] == 0
    assert {r[0] for r in conn.execute("SELECT name FROM workflow_definition")} == {"מחזור חיי פרויקט"}
    assert snapshot(conn)["field_definition"] == before["field_definition"]


BUILTIN_TABLES = {"category": "category", "priority": "priority_level", "status": "status_label",
                  "work_type": "work_type", "workflow": "workflow_definition"}


def declared_builtins() -> list[tuple[str, str]]:
    return (
        [("category", k) for k, _n, _c in seed_data.CATEGORIES]
        + [("priority", k) for k, _n, _c in seed_data.PRIORITIES]
        + [("status", k) for k, _n, _c in seed_data.STATUS_LABELS]
        + [("work_type", s.key) for s in seed_data.WORK_TYPES]
        + [("workflow", s.key) for s in seed_data.WORK_TYPES]
    )


def test_every_row_a_restore_adds_has_one_audited_mark_that_agrees_with_the_row(bare_session):
    session, conn = bare_session, bare_session.conn
    report = seed.restore_builtin_templates(session)
    assert len(report.added) == len(declared_builtins()) == 28
    for kind, key in declared_builtins():
        table, row = BUILTIN_TABLES[kind], seed.builtin_row(conn, kind, key)
        marks = conn.execute(
            "SELECT changes_json FROM audit_log WHERE entity_kind = ? AND entity_id = ? AND operation = ?",
            (table, row["id"], seed.OP_MARKED),
        ).fetchall()
        assert len(marks) == 1, (kind, key)
        changes = json.loads(marks[0][0])
        assert changes["uid"][1] == seed.builtin_uid(kind, key) == row["uid"]  # the trail ends at the row's uid
        assert changes["uid"][0] != changes["uid"][1]
        if kind in ("work_type", "workflow"):
            assert changes["is_builtin"] == [0, 1] and row["is_builtin"] == 1
        else:
            assert "is_builtin" not in changes
    assert t("audit.op.builtin_marked") != t("audit.op.unknown")


def test_the_seed_itself_writes_no_per_row_audit_not_even_for_the_marks(session):
    assert seed.OP_MARKED not in audit_ops(session.conn)
    assert audit_ops(session.conn) == ["defaults_seeded", "workspace_created"]


def test_the_first_seeding_records_none_as_the_version_it_replaced(session):
    row = session.conn.execute("SELECT changes_json FROM audit_log WHERE operation = 'defaults_seeded'").fetchone()
    assert json.loads(row[0]) == {"seed_version": [None, seed.SEED_VERSION]}


@pytest.mark.parametrize("stored, shown", [("-3", None), ("0", None), ('"1"', None), ("null", None)])
def test_a_meaningless_stored_version_is_recorded_as_not_seeded_before(bare_session, stored, shown):
    conn = bare_session.conn
    conn.execute("INSERT INTO workspace_setting(key, value_json) VALUES (?, ?)", (seed.SETTING_KEY, stored))
    seed.apply_defaults(conn)
    last = conn.execute("SELECT changes_json FROM audit_log WHERE operation = 'defaults_seeded'").fetchone()[0]
    assert json.loads(last)["seed_version"] == [shown, seed.SEED_VERSION]


def test_a_restore_never_lowers_the_version_mark_of_a_newer_application(session):
    conn = session.conn
    conn.execute("UPDATE workspace_setting SET value_json = '5' WHERE key = ?", (seed.SETTING_KEY,))
    raw_delete(conn, "category", "category", "meetings")
    assert seed.restore_builtin_templates(session).changed
    assert seed.stored_seed_version(conn) == 5


def test_a_stale_column_cache_does_not_break_a_restore(session, monkeypatch):
    conn = session.conn
    monkeypatch.setitem(store._COLUMN_CACHE, "category", frozenset(c for c in store.columns(conn, "category") if c != "sort_order"))
    raw_delete(conn, "category", "category", "meetings")
    assert [i.key for i in seed.restore_builtin_templates(session).added] == ["meetings"]
    assert "sort_order" in store.columns(conn, "category")


def test_a_database_refusal_while_stamping_is_a_validation_error_not_a_raw_sqlite_error(bare_session):
    conn = bare_session.conn
    before = snapshot(conn)
    conn.execute(
        "CREATE TEMP TRIGGER stamp_boom BEFORE UPDATE OF uid ON main.category BEGIN SELECT RAISE(ABORT, 'stamp_boom'); END"
    )
    try:
        with pytest.raises(RMError) as info:
            seed.restore_builtin_templates(bare_session)
    finally:
        conn.execute("DROP TRIGGER IF EXISTS temp.stamp_boom")
    assert info.value.code == "invalid_value" and "stamp_boom" in info.value.detail
    assert snapshot(conn) == before and not conn.in_transaction


# ---- what ships


def test_the_bundle_spec_ships_the_whole_resources_folder_and_both_templates_are_in_it():
    spec = (ROOT / "packaging" / "ResearchManager.spec").read_text(encoding="utf-8")
    assert 'datas=[(str(RES), "researchmanager/resources")]' in spec and 'RES = ROOT / "researchmanager" / "resources"' in spec
    for stem in seed.TEMPLATE_STEMS:
        assert (ROOT / "researchmanager" / "resources" / "templates" / f"{stem}.yaml").is_file()


def test_the_templates_are_found_where_the_bundle_puts_them(monkeypatch, tmp_path):
    """A frozen build resolves resources from ``sys._MEIPASS/researchmanager/resources`` (the layout the spec makes)."""
    bundled = tmp_path / "researchmanager" / "resources" / "templates"
    bundled.mkdir(parents=True)
    for stem in seed.TEMPLATE_STEMS:
        (bundled / f"{stem}.yaml").write_bytes(seed.template_path(stem).read_bytes())
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)
    assert app_paths.templates_dir() == bundled
    for stem in seed.TEMPLATE_STEMS:
        assert seed.template_path(stem) == bundled / f"{stem}.yaml"
        assert seed.load_template(stem)["name"] in ("ניהול ניסויים", "מחזור חיי פרויקט")
