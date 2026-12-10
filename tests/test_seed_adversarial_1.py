"""Seed, adversarial review 1 (correctness against the spec and the brief).

Written by a reviewer who did not write the seed. Every expectation comes from ``docs/MASTER_PROMPT.md`` (parsed
here, not retyped), from the brief, or from a rule the seed itself documents, never from the implementation.

1. spec fidelity: stage names parsed out of the spec, artefacts of the lifecycle stage by stage, Hebrew typography
   (final letters, niqqud, invisible characters), what the descriptions claim against what the structure is;
2. the shipped templates are USABLE: both are walked to completion through the real runtime (skip paths, rework
   loops, reopen, the gate overrides the descriptions promise and the ones they deny);
3. the restore rule: a missing built-in comes back where the seed's own list order puts it;
4. existing rows of the user: names folded the way a person reads them, a state never left without a label;
5. the guard (``seed.version``), worker threads, edits that survive a restore.
"""

from __future__ import annotations

import dataclasses
import json
import re
import threading
import unicodedata
from pathlib import Path

import pytest

from researchmanager.core import classification as cls
from researchmanager.core import people, projects, seed, seed_data, tasks
from researchmanager.core import workflow as engine
from researchmanager.core import workflow_defs as wd
from researchmanager.core import workflow_runtime as rt
from researchmanager.core import workspace as ws
from researchmanager.core import worktypes as wt
from researchmanager.core.constants import STATES
from researchmanager.database.connection import tx
from researchmanager.errors import ValidationError
from researchmanager.i18n.he_seed import PART

SPEC = Path(__file__).resolve().parents[1] / "docs" / "MASTER_PROMPT.md"

PRIORITY_ORDER = [name for _key, name, _color in seed_data.PRIORITIES]
CATEGORY_ORDER = [name for _key, name, _color in seed_data.CATEGORIES]
STATUS_ORDER = [name for _key, name, _color in seed_data.STATUS_LABELS]


# ------------------------------------------------------------------------------------------------ helpers


def spec_text() -> str:
    return SPEC.read_text(encoding="utf-8")


def spec_numbered_lines(start: str, end: str) -> list[tuple[str, str]]:
    """``(name, rest of the line)`` of every ``N. name — rest`` line between two markers of the spec."""
    body = spec_text()
    body = body[body.index(start) : body.index(end)]
    return [(m.group(1).strip(), m.group(2)) for m in re.finditer(r"^\d+\. (.+?) — (.*)$", body, re.M)]


def all_template_texts() -> list[str]:
    """Every string of both bundled templates, of ``seed_data`` and of the seed's own catalog part."""
    out: list[str] = []

    def walk(node: object) -> None:
        if isinstance(node, str):
            out.append(node)
        elif dataclasses.is_dataclass(node) and not isinstance(node, type):
            for f in dataclasses.fields(node):
                walk(getattr(node, f.name))
        elif isinstance(node, dict):
            for value in node.values():
                walk(value)
        elif isinstance(node, (list, tuple)):
            for value in node:
                walk(value)

    for stem in seed.TEMPLATE_STEMS:
        walk(seed.load_template(stem))
    for table in (seed_data.CATEGORIES, seed_data.PRIORITIES, seed_data.STATUS_LABELS, seed_data.WORK_TYPES):
        walk(table)
    walk(list(PART.values()))
    return out


def published(conn, key: str) -> wd.VersionDescription:
    row = seed.builtin_row(conn, "workflow", key)
    assert row is not None, key
    version_id = wd.get_definition(conn, row["id"]).published_version_id
    assert version_id is not None
    return wd.describe_version(conn, version_id)


def position(described: wd.VersionDescription, stage_key: str) -> int:
    """1-based place of a stage in the ordered list (what a person reads as "stage N")."""
    return [s.stage_key for s in described.stages].index(stage_key) + 1


def delete_builtin(conn, table: str, kind: str, key: str) -> None:
    """The services only archive classification rows; raw SQL is the only way a built-in can go missing."""
    conn.execute("DELETE FROM " + table + " WHERE uid = ?", (seed.builtin_uid(kind, key),))


def names(conn, table: str) -> list[str]:
    return [r[0] for r in conn.execute("SELECT name FROM " + table + " ORDER BY id")]


def partial_experiments_state(session) -> None:
    """Classification plus the experiments work type, but no workflow (a workspace the restore must complete)."""
    helper = seed.SeedSession(session.conn)
    spec = seed_data.WORK_TYPES[0]
    with tx(session.conn):
        seed._ensure_classification(helper)
        seed._ensure(helper, "work_type", spec.key, spec.name, lambda: seed._create_work_type(helper, spec))


# ================================================================================================ 1. spec fidelity


def test_the_stage_names_are_the_ones_printed_in_the_spec_in_the_spec_order(session):
    experiments = [name for name, _rest in spec_numbered_lines("### Built-in editable example", "## 11. Progress")]
    lifecycle = [name for name, _rest in spec_numbered_lines("## 15. Configurable", "## 16. Deadline")]
    assert len(experiments) == 8 and len(lifecycle) == 7  # the parser found what the spec really lists
    assert [s.name for s in published(session.conn, "experiments").stages] == experiments
    assert [s.name for s in published(session.conn, "lifecycle7").stages] == lifecycle


def test_every_artefact_the_spec_names_for_a_lifecycle_stage_is_a_deliverable_of_that_stage(session):
    """The acronyms printed on the spec line of stage N must appear in the deliverables of stage N, not elsewhere."""
    lines = spec_numbered_lines("## 15. Configurable", "## 16. Deadline")
    described = published(session.conn, "lifecycle7")
    seen_any = False
    for stage, (name, rest) in zip(described.stages, lines, strict=True):
        acronyms = set(re.findall(r"\b(?:[A-Z]{2,}|PoC)\b", rest))
        text = " ".join(f"{d.name} {d.description or ''}" for d in stage.deliverables)
        for acronym in sorted(acronyms):
            seen_any = True
            assert re.search(r"(?<![A-Za-z])" + acronym + r"(?![A-Za-z])", text), (name, acronym)
    assert seen_any


def test_the_spec_artefacts_of_stage_one_two_and_seven_are_covered_in_hebrew_words_too(session):
    """Items the spec names without an acronym: charter, shortlist, demo assessment, acceptance certificate,
    runbooks, handover, retrospective, cutover and rollback."""
    described = published(session.conn, "lifecycle7")
    by_key = {s.stage_key: " ".join(f"{d.name} {d.description or ''}" for d in s.deliverables) for s in described.stages}
    assert "אמנת פרויקט" in by_key["discovery"]
    assert "רשימה קצרה" in by_key["market"] and "הערכת הדגמות" in by_key["market"]
    assert "מטריצת החלטה משוקללת" in by_key["tender"]
    for needed in ("תעודת קבלה", "מדריכי תפעול", "מסמכי העברה", "תחקיר לקחים", "הגירת נתונים", "דרך חזרה לאחור"):
        assert needed in by_key["launch"], needed


def test_the_weighted_matrix_is_described_with_the_four_criteria_the_spec_names(session):
    stage = next(s for s in published(session.conn, "lifecycle7").stages if s.stage_key == "tender")
    matrix = next(d for d in stage.deliverables if "מטריצת החלטה" in d.name)
    for criterion in ("עלות", "התאמה", "אבטחה", "לוח זמנים"):
        assert criterion in matrix.description
    assert "משקלות" in matrix.description and "עריכה" in matrix.description  # editable weights


def test_every_seeded_hebrew_text_is_typographically_clean(session):
    """Final letters only at the end of a word, none of the forms a keyboard never types, no invisible characters,
    no straight quotes inside Hebrew words, no stray spaces."""
    final, medial = "ךםןףץ", "כמנפצ"
    problems: list[str] = []
    for text in all_template_texts():
        if text != text.strip() or "  " in text or "\t" in text or "\n" in text:
            problems.append(f"spacing: {text[:50]!r}")
        if unicodedata.normalize("NFC", text) != text:
            problems.append(f"not NFC: {text[:50]!r}")
        if any(unicodedata.category(c) in ("Cc", "Cf", "Co", "Cs") for c in text):
            problems.append(f"invisible/control: {text[:50]!r}")
        if re.search(r"[֑-ׇיִ-ﭏ]", text):
            problems.append(f"niqqud or presentation form: {text[:50]!r}")
        if re.search(r"[א-ת][\"'][א-ת]", text):
            problems.append(f"straight quote inside a word: {text[:50]!r}")
        for word in re.findall(r"[א-ת]+", text):
            if any(c in final for c in word[:-1]) or word[-1] in medial:
                problems.append(f"final letter misuse {word!r}")
    assert problems == []


def test_hebrew_names_match_the_brief_character_for_character(session):
    conn = session.conn
    assert names(conn, "category") == [
        "מחקר ופיתוח", "פיתוח", "ניסויים", "חישובים", "רכש", "ציוד", "תחזוקה", "ניהול", "תיעוד", "פגישות",
        "הכשרה", "אישי", "אחר",
    ]  # fmt: skip
    assert names(conn, "priority_level") == ["דחוף", "גבוהה", "בינונית", "נמוכה"]
    assert names(conn, "status_label") == ["טרם התחיל", "בביצוע", "בהמתנה", "חסום", "מוקפא", "הושלם", "בוטל"]
    assert names(conn, "work_type") == ["ניהול ניסויים", "מחזור חיי פרויקט"]


def test_the_two_work_types_and_their_workflows_carry_the_same_names_and_flags(session):
    conn = session.conn
    for key in ("experiments", "lifecycle7"):
        type_row = seed.builtin_row(conn, "work_type", key)
        definition = seed.builtin_row(conn, "workflow", key)
        assert type_row["name"] == definition["name"]
        assert type_row["is_builtin"] == 1 and definition["is_builtin"] == 1
        assert type_row["default_workflow_id"] == definition["id"]
        assert type_row["archived_at"] is None and definition["archived_at"] is None


def test_the_descriptions_state_numbers_that_the_structure_really_has(session):
    """A template description is a promise: the stage numbers it quotes are the numbers of the stages it means."""
    conn = session.conn
    experiments = published(conn, "experiments")
    optional = [position(experiments, s.stage_key) for s in experiments.stages if s.is_optional]
    text = wd.get_definition(conn, seed.builtin_row(conn, "workflow", "experiments")["id"]).description
    assert optional == [3, 4]
    assert f"שלבים {optional[0]} ו-{optional[1]} הם שלבי רשות" in text
    gated = [position(experiments, s.stage_key) for s in experiments.stages if s.gates]
    assert gated == [7] and f"שלב {gated[0]} כולל שער אישור של הבודק" in text
    assert all(g.allow_override for s in experiments.stages for g in s.gates)  # "אפשר לעקוף ... עם סיבה מתועדת"

    lifecycle = published(conn, "lifecycle7")
    text = wd.get_definition(conn, seed.builtin_row(conn, "workflow", "lifecycle7")["id"]).description
    optional = [position(lifecycle, s.stage_key) for s in lifecycle.stages if s.is_optional]
    assert optional == [2, 3, 5]
    assert f"(שלבים {optional[0]}, {optional[1]} ו-{optional[2]} הם שלבי רשות)" in text
    gate_places = {g.name: position(lifecycle, s.stage_key) for s in lifecycle.stages for g in s.gates}
    assert sorted(gate_places.values()) == [1, 3, 4, 7]
    assert (
        "אישור פנימי בשלב 1, בחירת ספק בשלב 3, החלטת המשך, עצירה או חזרה בשלב 4 ואישור סגירה בשלב 7" in text
    )
    assert not any(g.allow_override for s in lifecycle.stages for g in s.gates) and "אין עקיפה של שער" in text
    assert all(s.duration_days is None for s in lifecycle.stages) and "אין משכי זמן ברירת מחדל" in text


def test_the_two_rfd_deliverables_point_at_each_other_with_the_right_stage_number(session):
    lifecycle = published(session.conn, "lifecycle7")
    discussion = next(d for s in lifecycle.stages for d in s.deliverables if d.name.startswith("דיון בארכיטקטורה"))
    demo = next(d for s in lifecycle.stages for d in s.deliverables if d.name.startswith("בקשה להדגמה"))
    assert f"שלב {position(lifecycle, 'market')}" in discussion.description
    assert f"שלב {position(lifecycle, 'discovery')}" in demo.description


def test_durations_are_whole_positive_workdays_and_the_basis_is_workdays(session):
    conn = session.conn
    for stage in published(conn, "experiments").stages:
        assert isinstance(stage.duration_days, int) and stage.duration_days >= 1
        assert stage.duration_basis == "workdays"
    for stage in published(conn, "lifecycle7").stages:
        assert stage.duration_days is None and stage.duration_basis == "workdays"


def test_only_the_reviewer_stage_has_a_reviewer_and_it_is_the_one_with_the_gate(session):
    experiments = published(session.conn, "experiments")
    reviewed = [s.stage_key for s in experiments.stages if s.reviewer_label]
    assert reviewed == ["verify"]
    gate = experiments.stages[6].gates[0]
    assert gate.approver_label == experiments.stages[6].reviewer_label


def test_the_experiment_outcome_is_an_optional_field_apart_from_the_execution_state(session):
    conn = session.conn
    experiments = seed.builtin_row(conn, "work_type", "experiments")
    fields = {f.key: f for f in wt.describe_fields(conn, experiments["id"])}
    assert len(fields) == 17 and not any(f.required for f in fields.values())
    outcome = fields["outcome"]
    assert outcome.data_type == "choice" and [c.label for c in outcome.choices] == [
        "הושלם בהצלחה", "לא הושלם", "לא חד-משמעי", "נכשל",
    ]  # fmt: skip
    assert "מצב הביצוע" in outcome.help
    assert fields["repetitions"].unit == "חזרות" and fields["repetitions"].data_type == "number"
    assert fields["raw_data_link"].data_type == "resource"
    assert {fields["operator"].data_type, fields["reviewer"].data_type} == {"person"}
    labels = [f.label for f in wt.describe_fields(conn, experiments["id"])]
    assert labels[:3] == ["מזהה ניסוי", "שאלת מחקר", "מטרה / השערה"] and labels[-1] == "תוצאת הניסוי"


# ================================================================================================ 2. usable templates


def _field_value(spec, person_id: int):
    kind = spec.data_type
    if kind in ("text", "longtext"):
        return "ערך"
    if kind == "person":
        return person_id
    if kind == "date":
        return "2026-01-05"
    if kind == "number":
        return 3
    if kind == "choice":
        return spec.choices[0].id
    raise AssertionError(kind)


class Driver:
    """Walks an instance of a seeded template through the real runtime, satisfying prerequisites as a person would."""

    def __init__(self, session, kind: str, entity: int, work_type_id: int, instance: int) -> None:
        self.s, self.conn, self.kind, self.entity, self.instance = session, session.conn, kind, entity, instance
        self.person = people.create_person(session, "אדם לבדיקה")
        self.fields = {f.id: f for f in wt.describe_fields(self.conn, work_type_id)}

    def option(self, kind: str, target: str):
        summary = engine.instance_summary(self.conn, self.instance)
        return next(o for o in summary.next_transitions if o.kind == kind and o.target.stage_key == target)

    def satisfy(self, option, *, skip_gates: bool = False) -> None:
        for unmet in option.unmet:
            if unmet.kind == "required_field":
                spec = self.fields[unmet.ref]
                wt.set_values(self.s, self.kind, self.entity, {spec.id: _field_value(spec, self.person)})
            elif unmet.kind == "gate":
                if not skip_gates:
                    rt.decide_gate(self.s, self.instance, unmet.ref, "approved")
            elif unmet.kind == "deliverable":
                sql = (
                    "SELECT di.id FROM deliverable_instance di JOIN stage_instance si ON si.id = di.stage_instance_id "
                    "WHERE si.instance_id = ? AND di.deliverable_def_id = ? ORDER BY si.visit_no DESC"
                )
                row = self.conn.execute(sql, (self.instance, unmet.ref)).fetchone()
                rt.set_deliverable_state(self.s, row[0], "accepted")
            else:  # steps_open: a seeded stage never demands its steps
                raise AssertionError(unmet.kind)

    def go(self, kind: str, target: str, **kw) -> None:
        self.satisfy(self.option(kind, target))
        refreshed = self.option(kind, target)
        assert not refreshed.unmet, [u.message() for u in refreshed.unmet]
        rt.transition(self.s, self.instance, refreshed.id, reason="סיבה לבדיקה", **kw)

    def stage(self) -> str:
        return engine.instance_summary(self.conn, self.instance).current_stage.stage_key

    def complete(self) -> None:
        try:
            rt.complete_instance(self.s, self.instance)
        except engine.PrerequisitesUnmet as exc:
            self.satisfy(type("Fake", (), {"unmet": exc.unmet})())
            rt.complete_instance(self.s, self.instance)


def start_experiment(session) -> Driver:
    experiments = seed.builtin_row(session.conn, "work_type", "experiments")
    task = tasks.create_task(session, "ניסוי לבדיקה", work_type_id=experiments["id"])
    return Driver(session, "task", task, experiments["id"], rt.start_instance(session, "task", task))


def start_lifecycle(session) -> Driver:
    lifecycle = seed.builtin_row(session.conn, "work_type", "lifecycle7")
    project = projects.create_project(session, "פרויקט לבדיקה", work_type_id=lifecycle["id"])
    return Driver(session, "project", project, lifecycle["id"], rt.start_instance(session, "project", project))


def test_an_experiment_can_be_run_through_every_stage_and_completed(session):
    d = start_experiment(session)
    for target in ("design", "prepare", "calibrate", "execute", "analyze", "verify", "summarize"):
        d.go("advance", target)
        assert d.stage() == target
    d.complete()
    summary = engine.instance_summary(session.conn, d.instance)
    assert summary.status == "completed" and summary.terminal_reached
    assert summary.skipped_keys == () and summary.returned_keys == ()


def test_a_simple_experiment_skips_both_optional_stages_and_only_those(session):
    d = start_experiment(session)
    d.go("advance", "design")
    d.go("skip", "execute")
    summary = engine.instance_summary(session.conn, d.instance)
    assert set(summary.skipped_keys) == {"prepare", "calibrate"} and d.stage() == "execute"
    for target in ("analyze", "verify", "summarize"):
        d.go("advance", target)
    d.complete()


def test_every_skip_of_either_template_is_a_move_the_engine_accepts_from_the_first_stage_on(session):
    """No skip is declared that the engine would refuse because a stage in between is not optional."""
    for key in ("experiments", "lifecycle7"):
        described = published(session.conn, key)
        order = [s.stage_key for s in described.stages]
        optional = {s.stage_key for s in described.stages if s.is_optional}
        for transition in described.transitions:
            if transition.kind != "skip":
                continue
            between = order[order.index(transition.from_key) + 1 : order.index(transition.to_key)]
            assert between and set(between) <= optional, (key, transition.from_key, transition.to_key)


def test_a_failed_experiment_can_be_repeated_and_the_gate_must_be_decided_again(session):
    d = start_experiment(session)
    for target in ("design", "prepare", "calibrate", "execute", "analyze", "verify"):
        d.go("advance", target)
    d.satisfy(d.option("advance", "summarize"))  # approve the review once
    assert not d.option("advance", "summarize").unmet
    # the reviewer is not satisfied after all: return for another run (a reason is required by the template)
    with pytest.raises(ValidationError) as caught:
        rt.transition(session, d.instance, d.option("rework", "execute").id)
    assert caught.value.code == "reason_required"
    d.go("rework", "execute")
    assert d.stage() == "execute"
    for target in ("analyze", "verify"):
        d.go("advance", target)
    unmet = d.option("advance", "summarize").unmet
    assert [u.kind for u in unmet] == ["gate"]  # the earlier approval belongs to the earlier visit


def test_returning_for_rework_never_needs_the_approval_that_is_being_withheld(session):
    d = start_experiment(session)
    for target in ("design", "prepare", "calibrate", "execute", "analyze", "verify"):
        d.go("advance", target)
    for target in ("execute", "design"):
        option = d.option("rework", target)
        assert option.unmet == () and option.requires_reason
    d.go("rework", "design")
    assert d.stage() == "design"


def test_the_experiment_gate_can_be_overridden_only_with_a_reason(session):
    d = start_experiment(session)
    for target in ("design", "prepare", "calibrate", "execute", "analyze", "verify"):
        d.go("advance", target)
    option = d.option("advance", "summarize")
    d.satisfy(option, skip_gates=True)
    option = d.option("advance", "summarize")
    gate = next(u for u in option.unmet if u.kind == "gate")
    assert gate.overridable and [u.kind for u in option.unmet] == ["gate"]
    with pytest.raises(ValidationError) as caught:
        rt.transition(session, d.instance, option.id, override_gate_ids=[gate.ref])
    assert caught.value.code == "override_reason_required"
    rt.transition(session, d.instance, option.id, override_gate_ids=[gate.ref], override_reason="הבודק בחופשה")
    row = session.conn.execute(
        "SELECT decision, override_reason, actor_label FROM gate_decision ORDER BY id DESC"
    ).fetchone()
    assert (row[0], row[1], row[2]) == ("overridden", "הבודק בחופשה", session.actor)


def test_a_closed_experiment_can_be_reopened_for_review_with_a_reason(session):
    d = start_experiment(session)
    for target in ("design", "prepare", "calibrate", "execute", "analyze", "verify", "summarize"):
        d.go("advance", target)
    d.complete()
    option = d.option("reopen", "verify")
    with pytest.raises(ValidationError) as caught:
        rt.transition(session, d.instance, option.id)
    assert caught.value.code == "reason_required"
    rt.transition(session, d.instance, option.id, reason="נמצאה טעות בחישוב")
    summary = engine.instance_summary(session.conn, d.instance)
    assert summary.status == "active" and d.stage() == "verify"


def test_an_internal_project_skips_procurement_and_legal_and_meets_none_of_their_gates(session):
    d = start_lifecycle(session)
    d.go("skip", "trials")
    assert set(engine.instance_summary(session.conn, d.instance).skipped_keys) == {"market", "tender"}
    d.go("skip", "delivery")
    assert d.stage() == "delivery"
    d.go("advance", "launch")
    d.complete()
    decided = {r[0] for r in session.conn.execute("SELECT gate_def_id FROM gate_decision")}
    tender_gate = next(
        g.id for s in published(session.conn, "lifecycle7").stages if s.stage_key == "tender" for g in s.gates
    )
    assert tender_gate not in decided  # the vendor-selection gate was never asked of an internal project


def test_a_project_can_walk_all_seven_stages_repeat_the_trials_and_come_back_from_closure(session):
    d = start_lifecycle(session)
    for target in ("market", "tender", "trials"):
        d.go("advance", target)
    d.go("rework", "trials")  # repeat the verification: no reason demanded, no gate asked
    assert d.stage() == "trials"
    d.go("rework", "tender")  # back to vendor selection: the template asks for a reason
    for target in ("trials", "contract", "delivery", "launch"):
        d.go("advance", target)
    d.complete()
    rt.transition(session, d.instance, d.option("reopen", "delivery").id, reason="נדרש תיקון")
    assert d.stage() == "delivery" and engine.instance_summary(session.conn, d.instance).status == "active"


def test_no_lifecycle_gate_can_be_overridden_and_none_is_ever_decided_by_the_system(session):
    d = start_lifecycle(session)
    option = d.option("advance", "market")
    d.satisfy(option, skip_gates=True)
    option = d.option("advance", "market")
    gate = next(u for u in option.unmet if u.kind == "gate")
    assert not gate.overridable
    with pytest.raises(ValidationError) as caught:
        rt.transition(session, d.instance, option.id, override_gate_ids=[gate.ref], override_reason="דחוף")
    assert caught.value.code == "gate_not_overridable"
    assert session.conn.execute("SELECT COUNT(*) FROM gate_decision").fetchone()[0] == 0


def test_a_launched_project_cannot_complete_without_its_closure_approval_and_handover(session):
    d = start_lifecycle(session)
    d.go("skip", "trials")
    d.go("skip", "delivery")
    d.go("advance", "launch")
    with pytest.raises(engine.PrerequisitesUnmet) as caught:
        rt.complete_instance(session, d.instance)
    kinds = sorted({u.kind for u in caught.value.unmet})
    assert kinds == ["deliverable", "gate"]
    assert {u.message_key for u in caught.value.unmet if u.kind == "deliverable"} == {"wfrt.unmet.deliverable"}


# ================================================================================================ 3. the restore rule


@pytest.mark.parametrize("key", [key for key, _name, _color in seed_data.PRIORITIES])
def test_a_restored_priority_returns_at_its_place_in_the_list_not_after_the_least_urgent(session, key):
    """Documented rule of the seed: "Rank 1 is the most urgent; the list order is the rank order"."""
    conn = session.conn
    delete_builtin(conn, "priority_level", "priority", key)
    report = seed.restore_builtin_templates(session)
    assert [i.key for i in report.added] == [key]
    rows = cls.list_priorities(conn)
    assert [r["name"] for r in rows] == PRIORITY_ORDER
    assert [r["rank"] for r in rows] == [1, 2, 3, 4]


def test_a_restored_urgent_priority_is_not_the_least_urgent_one(session):
    conn = session.conn
    delete_builtin(conn, "priority_level", "priority", "urgent")
    seed.restore_builtin_templates(session)
    urgent = seed.builtin_row(conn, "priority", "urgent")
    assert urgent["rank"] == 1


def test_a_restored_category_returns_at_its_place_in_the_seed_list(session):
    """``seed_data`` documents it: "The list order is the display order"."""
    conn = session.conn
    delete_builtin(conn, "category", "category", "research_dev")
    report = seed.restore_builtin_templates(session)
    assert [i.key for i in report.added] == ["research_dev"]
    assert [r["name"] for r in cls.list_categories(conn)] == CATEGORY_ORDER


def test_a_restored_status_label_returns_at_its_place_in_the_seed_list(session):
    conn = session.conn
    delete_builtin(conn, "status_label", "status", "not_started")
    report = seed.restore_builtin_templates(session)
    assert [i.key for i in report.added] == ["not_started"]
    assert [r["name"] for r in cls.list_status_labels(conn)] == STATUS_ORDER


def test_restore_after_the_user_published_a_newer_version_keeps_that_version(session):
    conn = session.conn
    definition = seed.builtin_row(conn, "workflow", "experiments")["id"]
    wd.ensure_draft(session, definition)
    wd.publish_draft(session, definition)
    before = wd.get_definition(conn, definition).published_version_id
    assert seed.restore_builtin_templates(session) == seed.RestoreReport()
    assert wd.get_definition(conn, definition).published_version_id == before
    assert conn.execute("SELECT COUNT(*) FROM workflow_version WHERE definition_id = ?", (definition,)).fetchone()[0] == 2


def test_restore_re_adds_the_default_category_link_only_through_the_live_builtin_category(bare_session):
    session, conn = bare_session, bare_session.conn
    helper = seed.SeedSession(conn)
    with tx(conn):
        seed._ensure_classification(helper)
    category = seed.builtin_row(conn, "category", "experiments")
    cls.update_category(session, category["id"], {"name": "מעבדה"})  # renamed: still the built-in by its key
    seed.restore_builtin_templates(session)
    experiments = seed.builtin_row(conn, "work_type", "experiments")
    assert experiments["default_category_id"] == category["id"]


def test_restore_never_gives_a_new_work_type_an_archived_default_category(bare_session):
    session, conn = bare_session, bare_session.conn
    helper = seed.SeedSession(conn)
    with tx(conn):
        seed._ensure_classification(helper)
    cls.archive_category(session, seed.builtin_row(conn, "category", "experiments")["id"])
    report = seed.restore_builtin_templates(session)
    assert ("work_type", "experiments") in {(i.kind, i.key) for i in report.added}
    assert seed.builtin_row(conn, "work_type", "experiments")["default_category_id"] is None


def test_restore_skips_a_workflow_whose_required_field_the_user_archived_and_imports_nothing(bare_session):
    session, conn = bare_session, bare_session.conn
    partial_experiments_state(session)
    experiments = seed.builtin_row(conn, "work_type", "experiments")
    operator = next(f for f in wt.describe_fields(conn, experiments["id"]) if f.key == "operator")
    wt.archive_field(session, operator.id)
    report = seed.restore_builtin_templates(session)
    assert seed.SeedItem("workflow", "experiments", "ניהול ניסויים", "dependency_missing") in report.skipped
    assert seed.builtin_row(conn, "workflow", "experiments") is None
    assert conn.execute("SELECT COUNT(*) FROM workflow_definition").fetchone()[0] == 1  # only the lifecycle
    assert conn.execute("SELECT COUNT(*) FROM stage_def").fetchone()[0] == 7


def test_a_report_line_is_hebrew_and_names_the_reason_for_every_skipped_item(session):
    conn = session.conn
    delete_builtin(conn, "category", "category", "personal")
    cls.create_category(session, "אישי")
    delete_builtin(conn, "priority_level", "priority", "low")
    cls.create_priority(session, "נמוכה")
    report = seed.restore_builtin_templates(session)
    assert {(i.key, i.reason) for i in report.skipped} == {("personal", "name_taken"), ("low", "name_taken")}
    lines = report.lines()
    assert len(lines) == 2 and all(re.search(r"[א-ת]", line) and "{" not in line for line in lines)


# ================================================================================================ 4. rows the user already has


@pytest.mark.parametrize(
    "variant",
    ["אַחֵר", "‏אחר", "אחר‏", "א‍חר", "  אחר  "],
    ids=["niqqud", "rlm-before", "rlm-after", "zwj-inside", "padded"],
)
def test_a_user_category_that_reads_like_a_builtin_name_is_not_duplicated(bare_session, variant):
    session, conn = bare_session, bare_session.conn
    mine = cls.create_category(session, variant)
    seed.apply_defaults(conn)
    assert conn.execute("SELECT COUNT(*) FROM category").fetchone()[0] == 13
    assert seed.builtin_row(conn, "category", "other") is None  # the user's row keeps the name; nothing was forced
    assert conn.execute("SELECT id FROM category WHERE name_norm = ?", (cls.name_key("אחר"),)).fetchone()[0] == mine


def test_user_names_that_read_like_builtin_names_never_produce_a_visual_duplicate(bare_session):
    session, conn = bare_session, bare_session.conn
    cls.create_priority(session, "דחוף‏")
    cls.create_status_label(session, "חסום‏", "blocked")
    wd.create_definition(session, "מחזור חיי פרויקט‏")
    seed.apply_defaults(conn)
    for table in ("priority_level", "status_label", "workflow_definition"):
        keys = [cls.name_key(n) for n in names(conn, table)]
        assert len(keys) == len(set(keys)), table


def test_a_user_work_type_that_reads_like_a_builtin_name_is_not_duplicated_either(bare_session):
    """Categories, priorities, labels and workflows already fold invisible characters; the seed promises that a
    name a live row holds is never added again, so two work types that look the same must not appear."""
    session, conn = bare_session, bare_session.conn
    wt.create_work_type(session, "ניהול ניסויים\u200f", applies_task=True)  # pasted with a right-to-left mark
    seed.apply_defaults(conn)
    keys = [cls.name_key(r[0]) for r in conn.execute("SELECT name FROM work_type WHERE archived_at IS NULL")]
    assert len(keys) == len(set(keys)), keys


def test_a_state_whose_label_name_is_held_by_another_state_still_gets_a_default_label(bare_session):
    """Exactly one default label per execution state is a promise of the seed (and an invariant of the
    classification service: "A state never ends up without a usable label")."""
    session, conn = bare_session, bare_session.conn
    cls.create_status_label(session, "הושלם", "cancelled")  # the user's label took a built-in name for another state
    seed.apply_defaults(conn)
    defaults = {s: cls.default_status_label(conn, s) for s in STATES}
    assert [s for s, row in defaults.items() if row is None] == []
    for state in STATES:
        rows = conn.execute(
            "SELECT COUNT(*) FROM status_label WHERE semantic = ? AND is_default = 1 AND archived_at IS NULL", (state,)
        ).fetchone()[0]
        assert rows == 1, state


def test_apply_defaults_on_a_workspace_with_user_rows_changes_none_of_them(bare_session):
    session, conn = bare_session, bare_session.conn
    mine = cls.create_category(session, "מעבדה", color="#123456")
    person = people.create_person(session, "דנה")
    before = [tuple(r) for r in conn.execute("SELECT * FROM category WHERE id = ?", (mine,))]
    seed.apply_defaults(conn)
    assert [tuple(r) for r in conn.execute("SELECT * FROM category WHERE id = ?", (mine,))] == before
    assert conn.execute("SELECT COUNT(*) FROM person WHERE id = ?", (person,)).fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM person").fetchone()[0] == 1  # the seed adds no person
    assert conn.execute("SELECT COUNT(*) FROM category").fetchone()[0] == 14


# ================================================================================================ 5. guard, threads


def _set_version(conn, raw: str) -> None:
    conn.execute(
        "INSERT INTO workspace_setting(key, value_json) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json",
        (seed.SETTING_KEY, raw),
    )


@pytest.mark.parametrize("raw", ['"1"', "true", "null", "1.0", "-3", "0", "[1]", '{"v":1}', '"abc"'])
def test_an_unreadable_or_old_seed_version_means_not_seeded_and_the_rerun_changes_nothing_else(session, raw):
    conn = session.conn
    _set_version(conn, raw)
    assert seed.stored_seed_version(conn) < seed.SEED_VERSION
    before = {t: conn.execute("SELECT COUNT(*) FROM " + t).fetchone()[0] for t in ("category", "work_type", "stage_def")}
    seed.apply_defaults(conn)
    after = {t: conn.execute("SELECT COUNT(*) FROM " + t).fetchone()[0] for t in before}
    assert after == before
    assert json.loads(conn.execute("SELECT value_json FROM workspace_setting WHERE key = ?",
                                   (seed.SETTING_KEY,)).fetchone()[0]) == seed.SEED_VERSION


def test_a_workspace_marked_by_a_newer_seed_is_left_alone_even_when_rows_are_missing(session):
    conn = session.conn
    _set_version(conn, str(seed.SEED_VERSION + 1))
    delete_builtin(conn, "category", "category", "meetings")
    before = conn.execute("SELECT COUNT(*) FROM category").fetchone()[0]
    seed.apply_defaults(conn)
    assert conn.execute("SELECT COUNT(*) FROM category").fetchone()[0] == before
    assert seed.stored_seed_version(conn) == seed.SEED_VERSION + 1  # not downgraded


def test_a_workspace_created_on_a_worker_thread_is_seeded_like_any_other(ws_dir):
    """The create dialog runs ``create_workspace`` on the worker pool, not on the GUI thread."""
    path = ws_dir / "thread.rmdb"
    failures: list[BaseException] = []

    def work() -> None:
        try:
            ws.create_workspace(path, "בחוט", actor="בודק")
        except BaseException as exc:  # noqa: BLE001 - reported to the main thread
            failures.append(exc)

    worker = threading.Thread(target=work)
    worker.start()
    worker.join(60)
    assert not worker.is_alive() and failures == []
    opened = ws.open_workspace(path, read_only=True, actor="בודק")
    try:
        conn = opened.conn
        assert conn.execute("SELECT COUNT(*) FROM category").fetchone()[0] == 13
        assert conn.execute("SELECT COUNT(*) FROM workflow_definition WHERE is_builtin = 1").fetchone()[0] == 2
        assert seed.stored_seed_version(conn) == seed.SEED_VERSION
    finally:
        opened.close()


def test_two_new_workspaces_agree_on_the_identity_of_every_builtin(make_workspace):
    uids = []
    for _ in range(2):
        s = ws.open_workspace(make_workspace(), read_only=True, actor="בודק")
        try:
            uids.append(
                sorted(
                    (table, r[0])
                    for table in ("category", "priority_level", "status_label", "work_type", "workflow_definition")
                    for r in s.conn.execute("SELECT uid FROM " + table)
                )
            )
        finally:
            s.close()
    assert uids[0] == uids[1] and len(uids[0]) == 13 + 4 + 7 + 2 + 2


@pytest.mark.parametrize("kind", ["Category", "CATEGORY", "", "work-type", "workflow ", "status_label"])
def test_an_unknown_kind_is_a_key_error_for_both_identity_functions(session, kind):
    with pytest.raises(KeyError):
        seed.builtin_uid(kind, "x")
    with pytest.raises(KeyError):
        seed.builtin_row(session.conn, kind, "x")


def test_the_seed_writes_exactly_one_audit_row_and_it_is_attributed_to_the_system(make_workspace):
    s = ws.open_workspace(make_workspace(), read_only=True, actor="בודק")
    try:
        rows = s.conn.execute(
            "SELECT actor_label, entity_kind, entity_id, operation FROM audit_log WHERE operation = 'defaults_seeded'"
        ).fetchall()
    finally:
        s.close()
    assert [tuple(r) for r in rows] == [(PART["seed.actor"], "workspace", None, "defaults_seeded")]
