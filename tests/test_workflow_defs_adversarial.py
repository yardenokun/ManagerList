"""Adversarial tests for the workflow-definition builder and the template import/export (independent reviewer).

Strategy
* A model-free random walk over the whole public API (drafts, publish, discard, archive, every kind of edit with
  deliberately hostile choices) that re-checks the structural invariants from raw SQL after EVERY step: sequential
  versions with the status pattern ``retired* published? draft?``, immutability of non-draft versions, dense
  positions, one initial stage, atomic refusals.
* A diff oracle written against raw SQL that shares no code with ``workflow_defs_diff``.
* Export -> import round trips of randomly built definitions.
* Hostile input for the importer (huge numbers, tags behind directives, unbounded error echo).
* Unicode / Hebrew edge cases (invisible characters, look-alike names).

Tests under "KNOWN DEFECTS" assert the behaviour the spec and the module docstrings promise; they fail until the
implementation is fixed. Everything else documents behaviour that is correct today and must stay that way.
"""

from __future__ import annotations

import random
import re
import sqlite3
import time

import pytest
from helpers_workflow import (
    build_experiments,
    build_lifecycle,
    make_linear,
    make_work_type,
    row_counts,
    stage_by_key,
)

from researchmanager.core import store
from researchmanager.core import workflow_defs as wd
from researchmanager.core import workflow_io as wio
from researchmanager.core import worktypes as wt
from researchmanager.core.workflow_io import WorkflowImportError, import_definition, load_yaml, validate_template
from researchmanager.errors import ReadOnlyWorkspace, RMError, ValidationError
from researchmanager.i18n import t
from researchmanager.i18n.he import STRINGS


@pytest.fixture
def s(bare_session):
    """Writable session on an unseeded workspace (exact counts, no clashes with shipped templates)."""
    return bare_session


def refuses(code: str, fn, *args, **kwargs) -> ValidationError:
    with pytest.raises(ValidationError) as err:
        fn(*args, **kwargs)
    assert err.value.code == code, (err.value.code, err.value.detail)
    return err.value


# ==================================================================================================== raw oracle

STAGE_COLS = (
    "name", "description", "is_optional", "is_initial", "is_terminal", "duration_days", "duration_basis",
    "owner_label", "reviewer_label", "entry_criteria", "exit_criteria", "require_steps_done", "color",
)
GATE_COLS = ("kind", "applies_on", "name", "description", "allow_override", "approver_label")
DELIVERABLE_COLS = ("name", "description", "required")
STEP_COLS = ("name", "description", "weight")


def lineage(uid: str) -> str:
    return uid.split("~", 1)[0]


def raw_items(conn, table: str, stage_id: int, cols: tuple[str, ...]) -> list[tuple[str, tuple]]:
    rows = conn.execute(f"SELECT * FROM {table} WHERE stage_id = ? ORDER BY position, id", (stage_id,))  # noqa: S608
    return [(lineage(r["uid"]), tuple(r[c] for c in cols)) for r in rows]


def raw_snapshot(conn, version_id: int) -> dict:
    """Everything a version contains, read straight from the tables (ids and uids excluded except item lineage)."""
    order, stages = [], {}
    for r in conn.execute("SELECT * FROM stage_def WHERE version_id = ? ORDER BY position, id", (version_id,)):
        order.append(r["stage_key"])
        stages[r["stage_key"]] = {
            **{c: r[c] for c in STAGE_COLS},
            "position": r["position"],
            "gates": raw_items(conn, "gate_def", r["id"], GATE_COLS),
            "deliverables": raw_items(conn, "deliverable_def", r["id"], DELIVERABLE_COLS),
            "steps": raw_items(conn, "step_template", r["id"], STEP_COLS),
            "fields": sorted(
                x[0] for x in conn.execute("SELECT field_id FROM stage_required_field WHERE stage_id = ?", (r["id"],))
            ),
        }
    transitions = {}
    for r in conn.execute(
        "SELECT t.*, f.stage_key AS fk, g.stage_key AS tk FROM transition_def t "
        "JOIN stage_def f ON f.id = t.from_stage_id JOIN stage_def g ON g.id = t.to_stage_id WHERE t.version_id = ?",
        (version_id,),
    ):
        transitions[(r["fk"], r["tk"], r["kind"])] = (r["label"], r["requires_reason"])
    return {"order": order, "stages": stages, "transitions": transitions}


def whole_world(conn) -> tuple:
    """Hashable picture of every builder table (to prove that a refused call changed nothing)."""
    tables = ("workflow_definition", "workflow_version", "stage_def", "stage_required_field", "transition_def",
              "gate_def", "deliverable_def", "step_template", "audit_log")
    return tuple(
        tuple(tuple(r) for r in conn.execute(f"SELECT * FROM {t_} ORDER BY 1, 2")) for t_ in tables  # noqa: S608
    )


def item_expectation(old: list, new: list) -> dict[str, tuple[str, set[str]]]:
    """{lineage: (status, changed field names)} for gates/deliverables/steps, computed independently."""
    o, n = dict(old), dict(new)
    common_old = [k for k, _ in old if k in n]
    common_new = [k for k, _ in new if k in o]
    out: dict[str, tuple[str, set[str]]] = {}
    for k in n:
        if k not in o:
            out[k] = ("added", set())
    for k in o:
        if k not in n:
            out[k] = ("removed", set())
    for k in common_old:
        differing = {i for i, (a, b) in enumerate(zip(o[k], n[k], strict=True)) if a != b}
        reorder = common_old.index(k) != common_new.index(k)
        if differing or reorder:
            out[k] = ("changed", differing | ({-1} if reorder else set()))
    return out


def name_changes(kind_cols: tuple[str, ...], marks: set[str]) -> set[str]:
    return {"order" if m == -1 else kind_cols[m] for m in marks}  # type: ignore[comparison-overlap]


def check_diff_against_oracle(conn, old_id: int, new_id: int) -> None:
    old, new = raw_snapshot(conn, old_id), raw_snapshot(conn, new_id)
    diff = wd.diff_versions(conn, old_id, new_id)
    old_keys, new_keys = set(old["stages"]), set(new["stages"])
    assert {d.stage_key for d in diff.added_stages} == new_keys - old_keys
    assert {d.stage_key for d in diff.removed_stages} == old_keys - new_keys
    common_old = [k for k in old["order"] if k in new_keys]
    common_new = [k for k in new["order"] if k in old_keys]
    assert [(m.stage_key, m.old_index, m.new_index) for m in diff.moved_stages] == [
        (k, common_old.index(k) + 1, common_new.index(k) + 1)
        for k in common_new
        if common_old.index(k) != common_new.index(k)
    ]
    expect_nonempty = bool(new_keys ^ old_keys) or bool(diff.moved_stages)
    for key in sorted(old_keys & new_keys):
        o, n = old["stages"][key], new["stages"][key]
        fields = {c for c in STAGE_COLS if o[c] != n[c]}
        gates = item_expectation(o["gates"], n["gates"])
        deliverables = item_expectation(o["deliverables"], n["deliverables"])
        steps = item_expectation(o["steps"], n["steps"])
        added_f, removed_f = set(n["fields"]) - set(o["fields"]), set(o["fields"]) - set(n["fields"])
        got = diff.stage(key)
        if not (fields or gates or deliverables or steps or added_f or removed_f):
            assert got is None, key
            continue
        expect_nonempty = True
        assert got is not None and got.status == "changed", key
        assert {c.field for c in got.changes} == fields, key
        for c in got.changes:
            assert (c.old, c.new) == (o[c.field], n[c.field]), (key, c.field)
        for label, cols, expected, items in (
            ("gates", GATE_COLS, gates, got.gates),
            ("deliverables", DELIVERABLE_COLS, deliverables, got.deliverables),
            ("steps", STEP_COLS, steps, got.step_templates),
        ):
            assert {i.ref: i.status for i in items} == {k: v[0] for k, v in expected.items()}, (key, label)
            for item in items:
                if item.status == "changed":
                    assert {c.field for c in item.changes} == name_changes(cols, expected[item.ref][1]), (key, label)
        assert len(got.required_fields) == len(added_f) + len(removed_f), key
        assert {i.status for i in got.required_fields} <= {"added", "removed"}
    transitions = set(old["transitions"]) ^ set(new["transitions"])
    changed = {k for k in set(old["transitions"]) & set(new["transitions"]) if old["transitions"][k] != new["transitions"][k]}
    assert {i.ref for i in diff.transitions} == {f"{a}>{b}:{k}" for a, b, k in transitions | changed}
    expect_nonempty = expect_nonempty or bool(transitions or changed)
    assert diff.is_empty == (not expect_nonempty)


# ==================================================================================================== random walk

FLAGS = ("is_optional", "is_terminal", "require_steps_done")
TEXTS = ("", "   ", "א", "בדיקה", "נִסּוּי", "ניסוי ך", "x" * 200, "x" * 201, "שורה\nשנייה", "a\x00b", "טקסט\u202eרע", None, 5)
KINDS = ("advance", "skip", "branch", "rework", "reopen", "bogus")
GOOD_TEXTS = ("שלב", "בדיקה", "נִסּוּי", "אישור", "ניתוח נתונים", "סיכום", "תכנון", "ביצוע", "כיול", "דוח")


class Walker:
    """Random-but-seeded user of the public API; every call may be refused, nothing may leak or half-apply."""

    def __init__(self, session, seed: int) -> None:
        self.s = session
        self.rng = random.Random(seed)
        self.definition_id = wd.create_definition(session, f"סיור {seed}")
        _wt, self.fields = make_work_type(session, f"סוג {seed}", ("aa", "bb", "cc"))
        self.archived_field = None
        self.refusals = 0
        self.applied = 0

    # -- helpers
    def draft(self):
        return wd.draft_version(self.s.conn, self.definition_id)

    def pick(self, sql: str, *params):
        rows = self.s.conn.execute(sql, params).fetchall()
        return self.rng.choice(rows)[0] if rows else None

    def stage(self, draft_only: bool = True):
        d = self.draft()
        if d is None:
            return None
        return self.pick("SELECT id FROM stage_def WHERE version_id = ?", d.id)

    def child(self, table: str):
        d = self.draft()
        return None if d is None else self.pick(f"SELECT id FROM {table} WHERE version_id = ?", d.id)  # noqa: S608

    def text(self, required: bool = True):
        if self.rng.random() < 0.8:
            return self.rng.choice(GOOD_TEXTS)
        value = self.rng.choice(TEXTS)
        return value if value is not None or not required else "שם"

    def normalise(self) -> None:
        """Repair the draft into something publishable using only public calls (a user fixing the problems)."""
        s, d = self.s, self.draft()
        if d is None:
            return
        conn = s.conn
        for number, row in enumerate(conn.execute("SELECT id FROM stage_def WHERE version_id = ? ORDER BY position, id", (d.id,)).fetchall(), start=1):
            wd.update_stage(s, row["id"], name=f"שלב {number}", is_optional=False, is_terminal=False, is_initial=number == 1)
        for row in conn.execute("SELECT id FROM transition_def WHERE version_id = ?", (d.id,)).fetchall():
            wd.remove_transition(s, row["id"])
        ids = [r["id"] for r in conn.execute("SELECT id FROM stage_def WHERE version_id = ? ORDER BY position, id", (d.id,))]
        if ids:
            wd.update_stage(s, ids[-1], is_terminal=True)
        for left, right in zip(ids, ids[1:], strict=False):
            wd.add_transition(s, left, right, "advance")
        for row in conn.execute("SELECT g.id FROM gate_def g WHERE g.version_id = ? AND g.kind = 'deliverable'", (d.id,)).fetchall():
            wd.update_gate(s, row["id"], kind="checklist")

    # -- one random action
    def act(self) -> str:
        rng = self.rng
        d = self.draft()
        choices = ["ensure", "ensure", "stage", "stage", "stage", "update_stage", "move_stage", "remove_stage",
                   "transition", "transition", "transition", "update_transition", "move_transition",
                   "remove_transition", "gate", "deliverable", "step", "update_child", "move_child", "remove_child",
                   "required", "publish", "publish", "normalise", "normalise", "discard", "notes", "archive", "restore", "ghost_edit"]
        op = rng.choice(choices)
        before = whole_world(self.s.conn)
        try:
            self.do(op, d)
        except (ValidationError, ReadOnlyWorkspace):
            self.refusals += 1
            assert whole_world(self.s.conn) == before, f"{op} was refused but changed the database"
        else:
            self.applied += 1
        return op

    def do(self, op: str, d) -> None:  # noqa: C901 - a flat dispatch table in disguise
        s, rng = self.s, self.rng
        did = self.definition_id
        if op == "normalise":
            self.normalise()
        elif op == "ensure":
            wd.ensure_draft(s, did)
        elif op == "stage":
            if d is None:
                return
            wd.add_stage(
                s, d.id, self.text(), position=rng.choice([None, None, 1, 2, 0, 99]),
                is_optional=rng.random() < 0.3, is_terminal=rng.random() < 0.2,
                is_initial=rng.choice([None, None, True, False]),
                duration_days=rng.choice([None, 0, 3, 36500, 36501, -1]),
                duration_basis=rng.choice(["calendar", "workdays", "weeks"]),
                color=rng.choice([None, "#A1B2C3", "red"]),
            )
        elif op == "update_stage":
            st = self.stage()
            if st is not None:
                change = rng.choice([
                    {"name": self.text()}, {"description": self.text(False)}, {"is_initial": rng.random() < 0.5},
                    {"is_optional": rng.random() < 0.5}, {"is_terminal": rng.random() < 0.5},
                    {"duration_days": rng.choice([None, 5, "5"])}, {"owner_label": self.text(False)},
                    {"color": rng.choice([None, "#00ff00", "#GGGGGG"])}, {"stage_key": "hijack"}, {},
                ])
                if "stage_key" in change:
                    with pytest.raises(ValueError):
                        wd.update_stage(s, st, **change)
                    return
                wd.update_stage(s, st, **change)
        elif op == "move_stage":
            st = self.stage()
            if st is not None:
                wd.move_stage(s, st, rng.choice([1, 2, 3, 0, 50]))
        elif op == "remove_stage":
            st = self.stage()
            if st is not None and rng.random() < 0.4:
                wd.remove_stage(s, st)
        elif op == "transition":
            a, b = self.stage(), self.stage()
            if a is not None and b is not None:
                wd.add_transition(s, a, b, rng.choice(KINDS), label=self.text(False),
                                  requires_reason=rng.random() < 0.5, position=rng.choice([None, None, 1, 2]))
        elif op == "update_transition":
            tr = self.child("transition_def")
            if tr is not None:
                wd.update_transition(s, tr, kind=rng.choice(KINDS), label=self.text(False))
        elif op == "move_transition":
            tr = self.child("transition_def")
            if tr is not None:
                wd.move_transition(s, tr, rng.choice([1, 2, 3]))
        elif op == "remove_transition":
            tr = self.child("transition_def")
            if tr is not None and rng.random() < 0.5:
                wd.remove_transition(s, tr)
        elif op in ("gate", "deliverable", "step"):
            st = self.stage()
            if st is None:
                return
            pos = rng.choice([None, None, 1, 2])
            if op == "gate":
                wd.add_gate(s, st, self.text(), kind=rng.choice(["approval", "checklist", "deliverable", "x"]),
                            applies_on=rng.choice(["entry", "exit"]), allow_override=rng.random() < 0.5, position=pos)
            elif op == "deliverable":
                wd.add_deliverable(s, st, self.text(), required=rng.random() < 0.5, position=pos)
            else:
                wd.add_step_template(s, st, self.text(), weight=rng.choice([None, 1, 2.5, 0, -1, float("nan")]), position=pos)
        elif op == "update_child":
            which = rng.choice(["gate_def", "deliverable_def", "step_template"])
            row = self.child(which)
            if row is not None:
                fn = {"gate_def": wd.update_gate, "deliverable_def": wd.update_deliverable,
                      "step_template": wd.update_step_template}[which]
                fn(s, row, name=self.text())
        elif op == "move_child":
            which = rng.choice(["gate_def", "deliverable_def", "step_template"])
            row = self.child(which)
            if row is not None:
                {"gate_def": wd.move_gate, "deliverable_def": wd.move_deliverable,
                 "step_template": wd.move_step_template}[which](s, row, rng.choice([1, 2, 3]))
        elif op == "remove_child":
            which = rng.choice(["gate_def", "deliverable_def", "step_template"])
            row = self.child(which)
            if row is not None and rng.random() < 0.5:
                {"gate_def": wd.remove_gate, "deliverable_def": wd.remove_deliverable,
                 "step_template": wd.remove_step_template}[which](s, row)
        elif op == "required":
            st = self.stage()
            if st is not None:
                ids = rng.sample(list(self.fields.values()), rng.randint(0, 3))
                wd.set_required_fields(s, st, ids)
        elif op == "publish":
            wd.publish_draft(s, did, notes=rng.choice([wd._UNSET, "הערה", "x" * 6000]))
        elif op == "discard":
            if rng.random() < 0.3:
                wd.discard_draft(s, did)
        elif op == "notes":
            if d is not None:
                wd.set_draft_notes(s, d.id, rng.choice([None, "הערה", "y" * 5001]))
        elif op == "archive":
            if rng.random() < 0.2:
                wd.archive_definition(s, did)
        elif op == "restore":
            wd.restore_definition(s, did)
        elif op == "ghost_edit":
            # an id that WAS a draft stage but now belongs to a published/retired version, or does not exist
            ghost = self.pick("SELECT s.id FROM stage_def s JOIN workflow_version v ON v.id = s.version_id "
                              "WHERE v.status <> 'draft' AND v.definition_id = ?", did)
            if ghost is not None:
                for call in (lambda: wd.update_stage(s, ghost, name="נוסף"), lambda: wd.remove_stage(s, ghost),
                             lambda: wd.add_gate(s, ghost, "ש"), lambda: wd.set_required_fields(s, ghost, [])):
                    refuses("wf_version_not_draft", call)


def check_invariants(conn, definition_id: int, frozen: dict[int, dict]) -> None:
    versions = conn.execute(
        "SELECT id, version_no, status FROM workflow_version WHERE definition_id = ? ORDER BY version_no", (definition_id,)
    ).fetchall()
    numbers = [v["version_no"] for v in versions]
    assert numbers == list(range(1, len(numbers) + 1)), f"version numbers must be sequential: {numbers}"
    pattern = "".join({"retired": "R", "published": "P", "draft": "D"}[v["status"]] for v in versions)
    assert re.fullmatch(r"R*P?D?", pattern), pattern
    if "R" in pattern:
        assert "P" in pattern, "a retired version implies a published successor"
    info = wd.get_definition(conn, definition_id)
    assert info.version_count == len(versions)
    for v in versions:
        snap = raw_snapshot(conn, v["id"])
        if v["status"] == "draft":
            frozen.pop(v["id"], None)
            assert [snap["stages"][k]["position"] for k in snap["order"]] == list(range(1, len(snap["order"]) + 1))
            assert sum(1 for st in snap["stages"].values() if st["is_initial"]) <= 1
            for row in conn.execute("SELECT id FROM stage_def WHERE version_id = ?", (v["id"],)).fetchall():
                for table in ("gate_def", "deliverable_def", "step_template"):
                    positions = [r[0] for r in conn.execute(
                        f"SELECT position FROM {table} WHERE stage_id = ? ORDER BY position, id", (row["id"],))]  # noqa: S608
                    assert positions == list(range(1, len(positions) + 1)), (table, positions)
        else:
            assert frozen.setdefault(v["id"], snap) == snap, f"version {v['version_no']} ({v['status']}) changed"
        # reads are pure functions of the stored state
        assert wd.validate_draft(conn, v["id"]) == wd.validate_draft(conn, v["id"])
        assert wd.describe_version(conn, v["id"]).stage_keys() == tuple(snap["order"])
    for first, second in zip(versions, versions[1:], strict=False):
        check_diff_against_oracle(conn, first["id"], second["id"])


@pytest.mark.parametrize("seed", range(8))
def test_random_walk_keeps_every_invariant(s, seed):
    walker = Walker(s, seed)
    frozen: dict[int, dict] = {}
    for step in range(220):
        walker.act()
        check_invariants(s.conn, walker.definition_id, frozen)
    assert walker.applied > 40 and walker.refusals > 20, (walker.applied, walker.refusals)
    assert not s.conn.in_transaction
    # whatever the walk produced exports to a template that imports into an identical structure
    for version in wd.list_versions(s.conn, walker.definition_id):
        if version.status != "draft":
            data = wio.export_definition(s.conn, walker.definition_id, version_id=version.id)
            assert load_yaml(wio.dump_yaml(data)) == data


def test_random_walk_reaches_published_versions(s):
    """The walk is only meaningful if it really publishes things; guard against a generator that never does."""
    published = 0
    for seed in range(40):
        w = Walker(s, 1000 + seed)
        for _ in range(60):
            w.act()
        published += len([v for v in wd.list_versions(s.conn, w.definition_id) if v.status != "draft"])
    assert published >= 5


# ==================================================================================================== diff oracle


def edited_pair(s):
    built = build_experiments(s, "השוואה", publish=True)
    v2 = wd.ensure_draft(s, built.definition_id)
    return built, v2


def test_diff_oracle_agrees_on_a_hand_made_change_of_everything(s):
    built, v2 = edited_pair(s)
    st = lambda key: stage_by_key(s.conn, v2, key)  # noqa: E731
    wd.update_stage(s, st("goal"), name="מטרה חדשה", duration_days=None, is_optional=True, color="#FFAA00")
    wd.move_stage(s, st("summarize"), 1)
    wd.remove_stage(s, st("calibrate"))
    new_stage = wd.add_stage(s, v2, "שלב חדש", stage_key="extra", is_optional=True)
    wd.add_transition(s, st("design"), new_stage, "branch", label="חדש")
    gate = s.conn.execute("SELECT id FROM gate_def WHERE stage_id = ? LIMIT 1", (st("verify"),)).fetchone()[0]
    wd.update_gate(s, gate, name="שער מחדש", allow_override=True, kind="checklist")
    wd.move_gate(s, gate, 1)
    wd.add_gate(s, st("verify"), "שער נוסף")
    deliverable = s.conn.execute("SELECT id FROM deliverable_def WHERE stage_id = ? ORDER BY position", (st("execute"),)).fetchall()
    wd.move_deliverable(s, deliverable[1][0], 1)
    step = s.conn.execute("SELECT id FROM step_template WHERE stage_id = ?", (st("analyze"),)).fetchone()[0]
    wd.update_step_template(s, step, weight=7.5)
    wd.set_required_fields(s, st("goal"), [built.fields["protocol_version"]])
    tr = s.conn.execute(
        "SELECT t.id FROM transition_def t JOIN stage_def f ON f.id = t.from_stage_id WHERE f.id = ? AND t.kind = 'rework' LIMIT 1",
        (st("verify"),),
    ).fetchone()[0]
    wd.update_transition(s, tr, label="תווית אחרת", requires_reason=False)
    check_diff_against_oracle(s.conn, built.version_id, v2)
    check_diff_against_oracle(s.conn, v2, built.version_id)  # and the reverse direction


def test_diff_of_a_removed_then_readded_stage_key_is_one_changed_stage(s):
    built, v2 = edited_pair(s)
    wd.remove_stage(s, stage_by_key(s.conn, v2, "prepare"))
    wd.add_stage(s, v2, "הכנות מחדש", stage_key="prepare", position=3)
    check_diff_against_oracle(s.conn, built.version_id, v2)
    entry = wd.diff_versions(s.conn, built.version_id, v2).stage("prepare")
    assert entry is not None and entry.status == "changed" and entry.renamed


# ==================================================================================================== round trips


def comparable(conn, version_id: int):
    snap = raw_snapshot(conn, version_id)
    snap["stages"] = {
        k: {**{c: v for c, v in st.items() if c not in ("gates", "deliverables", "steps", "fields")},
            "gates": [x[1] for x in st["gates"]], "deliverables": [x[1] for x in st["deliverables"]],
            "steps": [x[1] for x in st["steps"]],
            "fields": st["fields"]}
        for k, st in snap["stages"].items()
    }
    return snap


@pytest.mark.parametrize("seed", range(6))
def test_export_import_export_is_a_fixed_point_for_random_definitions(s, seed):
    walker = Walker(s, 500 + seed)
    for _ in range(150):
        walker.act()
    wd.restore_definition(s, walker.definition_id)
    for version in wd.list_versions(s.conn, walker.definition_id):
        data = wio.export_definition(s.conn, walker.definition_id, version_id=version.id)
        text = wio.dump_yaml(data)
        assert wio.dump_yaml(wio.export_definition(s.conn, walker.definition_id, version_id=version.id)) == text
        result = import_definition(s, load_yaml(text), require_publishable=False, name=f"עותק {seed} {version.id}")
        assert comparable(s.conn, result.version_id)["order"] == [x["key"] for x in data["stages"]]
        again = wio.export_definition(s.conn, result.definition_id)
        assert {**again, "name": data["name"]} == data, "export(import(export)) must be identical"
        # required fields are resolved in the same workspace, so nothing is lost
        assert not result.missing_fields
        original = comparable(s.conn, version.id)
        copy_ = comparable(s.conn, result.version_id)
        assert {k: v for k, v in copy_["stages"].items()} == original["stages"]
        assert copy_["transitions"] == original["transitions"]


def test_experiments_and_lifecycle_survive_a_yaml_round_trip_in_a_fresh_workspace(s, make_workspace):
    from researchmanager.core import workspace as ws

    for builder in (build_experiments, build_lifecycle):
        built = builder(s, publish=True)
        text = wio.dump_yaml(wio.export_definition(s.conn, built.definition_id))
        other = ws.open_workspace(make_workspace(seed=None), read_only=False, actor="בודק")
        try:
            if builder is build_experiments:
                make_work_type(other, "סוג של ניהול ניסויים", ("objective", "hypothesis", "protocol_version"))
            result = import_definition(other, load_yaml(text))
            assert wd.validate_draft(other.conn, result.version_id) == []
            assert not result.missing_fields
            assert wio.dump_yaml(wio.export_definition(other.conn, result.definition_id)) == text
        finally:
            other.close()


# ==================================================================================================== files and editors


LONG_TEXT = "משפט ארוך מאוד שממשיך ומתארך כדי שהכותב של YAML יאלץ לקפל אותו על פני כמה שורות " * 4
MULTILINE = "שורה ראשונה\n\nשורה שלישית אחרי שורה ריקה\n  שורה עם הזחה\nשורה אחרונה"


@pytest.mark.parametrize("transform", ["crlf", "bom", "bom+crlf", "trailing-blank-lines", "cr-only"])
def test_a_template_edited_in_a_windows_editor_still_loads_to_the_same_data(s, transform):
    built = make_linear(s, "עריכה", ("א", "ב"))
    first = next(iter(built.stages.values()))
    wd.update_stage(s, first, description=LONG_TEXT.strip(), entry_criteria=MULTILINE, exit_criteria="שורה עם רווח בסוף \nהמשך")
    data = wio.export_definition(s.conn, built.definition_id)
    text = wio.dump_yaml(data)
    edited = {
        "crlf": text.replace("\n", "\r\n"), "bom": "\ufeff" + text, "bom+crlf": "\ufeff" + text.replace("\n", "\r\n"),
        "trailing-blank-lines": text + "\n\n\n", "cr-only": text.replace("\n", "\r"),
    }[transform]
    for source in (edited, edited.encode("utf-8")):
        assert load_yaml(source) == data
        validate_template(load_yaml(source))


def test_a_template_saved_in_the_wrong_encoding_is_refused_with_a_clean_error(s):
    built = make_linear(s, "קידוד")
    text = wio.dump_yaml(wio.export_definition(s.conn, built.definition_id))
    for raw in (text.encode("utf-16"), text.encode("cp1255", errors="replace"), text.encode("utf-16-be")):
        with pytest.raises(WorkflowImportError) as err:
            load_yaml(raw)
        assert err.value.code in {"wf_import_unreadable", "wf_import_unsafe"} and hebrew_only(err.value.user_message())


def test_every_field_a_diff_can_name_has_a_hebrew_label():
    from researchmanager.core import workflow_defs_diff as dd

    fields = {*dd.STAGE_FIELDS, *dd.GATE_FIELDS, *dd.DELIVERABLE_FIELDS, *dd.STEP_FIELDS, *dd.TRANSITION_FIELDS, "order"}
    missing = sorted(f for f in fields if f"wfdef.diff.field.{f}" not in STRINGS)
    assert not missing, missing
    for status in ("added", "removed", "changed", "moved"):
        assert f"wfdef.diff.{status}" in STRINGS
    for group, values in (("kind", wd.TRANSITION_KINDS), ("gate_kind", wd.GATE_KINDS), ("status", wd.VERSION_STATUSES),
                          ("basis", wd.DURATION_BASES), ("applies_on", wd.GATE_APPLIES_ON)):
        assert all(f"wfdef.{group}.{v}" in STRINGS for v in values), group


def test_many_publications_keep_item_identity_stable_and_diffs_exact(s):
    built = build_experiments(s, "מחזורים")
    wd.publish_draft(s, built.definition_id)
    first_gates = [lineage(r[0]) for r in s.conn.execute("SELECT uid FROM gate_def WHERE version_id = ?", (built.version_id,))]
    for cycle in range(2, 26):
        draft = wd.ensure_draft(s, built.definition_id)
        wd.update_stage(s, stage_by_key(s.conn, draft, "goal"), duration_days=cycle)
        wd.add_deliverable(s, stage_by_key(s.conn, draft, "design"), f"תוצר {cycle}")
        wd.publish_draft(s, built.definition_id)
    versions = wd.list_versions(s.conn, built.definition_id)
    assert [v.version_no for v in versions] == list(range(1, 26))
    assert [v.status for v in versions] == ["retired"] * 24 + ["published"]
    latest = versions[-1].id
    assert wd.latest_published(s.conn, built.definition_id).id == latest
    gates = [r[0] for r in s.conn.execute("SELECT uid FROM gate_def WHERE version_id = ?", (latest,))]
    assert sorted(lineage(g) for g in gates) == sorted(first_gates)
    assert all(g.endswith("~25") and g.count("~") == 1 for g in gates), gates
    diff = wd.diff_versions(s.conn, versions[0].id, latest)
    assert [(i.status) for i in diff.stage("design").deliverables].count("added") == 24
    assert not diff.added_stages and not diff.removed_stages and not diff.transitions
    check_diff_against_oracle(s.conn, versions[0].id, latest)
    check_diff_against_oracle(s.conn, versions[10].id, versions[11].id)


def test_unique_names_are_unique_under_the_comparison_key_and_within_the_length_limit(s):
    for base in ("ש" * 200, "נִסּוּי  ארוך", "Mixed Case ך", "x" * 190 + " " * 9 + "y"):
        names = []
        for _ in range(14):
            result = import_definition(s, template_for(base), require_publishable=False)
            names.append(result.name)
        norms = [store.norm(n) for n in names]
        assert len(set(norms)) == 14, names
        assert all(0 < len(n) <= 200 and n == n.strip() for n in names), [len(n) for n in names]
        assert names[0] == base.strip() or names[0].startswith(base.strip()[:150])


def template_for(name: str) -> dict:
    return {"format": wio.FORMAT_ID, "schema_version": 1, "name": name, "stages": [{"key": "ab", "name": "שלב", "initial": True}]}


# ==================================================================================================== state machine


def test_publish_with_unacceptable_notes_leaves_the_previous_version_published(s):
    built = make_linear(s, "הערות", publish=True)
    v2 = wd.ensure_draft(s, built.definition_id)
    before = whole_world(s.conn)
    refuses("too_long", wd.publish_draft, s, built.definition_id, notes="x" * 5001)
    assert whole_world(s.conn) == before
    assert wd.get_version(s.conn, built.version_id).status == "published"
    assert wd.get_version(s.conn, v2).status == "draft"
    refuses("invalid_value", wd.publish_draft, s, built.definition_id, notes="a\x00b")
    assert wd.get_version(s.conn, built.version_id).status == "published"


def test_every_second_call_of_a_lifecycle_step_is_refused_or_idempotent(s):
    built = make_linear(s, "מחזור")
    did = built.definition_id
    assert wd.publish_draft(s, did) == built.version_id
    refuses("wf_no_draft", wd.publish_draft, s, did)  # nothing left to publish
    refuses("wf_no_draft", wd.discard_draft, s, did)
    first = wd.ensure_draft(s, did)
    assert wd.ensure_draft(s, did) == first
    wd.discard_draft(s, did)
    refuses("wf_no_draft", wd.discard_draft, s, did)
    assert [v.status for v in wd.list_versions(s.conn, did)] == ["published"]
    again = wd.ensure_draft(s, did)
    assert wd.get_version(s.conn, again).version_no == 2  # the discarded number is reused, no gap
    wd.archive_definition(s, did)
    ops = len(s.conn.execute("SELECT id FROM audit_log").fetchall())
    wd.archive_definition(s, did)  # already archived: nothing happens, nothing is audited
    assert len(s.conn.execute("SELECT id FROM audit_log").fetchall()) == ops
    refuses("wf_definition_archived", wd.ensure_draft, s, did)
    refuses("wf_definition_archived", wd.publish_draft, s, did)
    refuses("wf_definition_archived", wd.add_stage, s, again, "ש")
    wd.restore_definition(s, did)
    wd.restore_definition(s, did)
    assert len(wd.list_versions(s.conn, did)) == 2


def test_stage_keys_of_all_versions_stay_unique_per_version_but_may_repeat_across_versions(s):
    built = make_linear(s, "מפתחות", ("א", "ב"), publish=True)
    v2 = wd.ensure_draft(s, built.definition_id)
    assert [x.stage_key for x in wd.describe_version(s.conn, v2).stages] == list(built.stages)
    refuses("wf_stage_key_taken", wd.add_stage, s, v2, "כפול", stage_key=next(iter(built.stages)))
    wd.remove_stage(s, built.stages["stage_2"] and stage_by_key(s.conn, v2, "stage_2"))  # exists in the published v1
    fresh = wd.add_stage(s, v2, "חדש")
    key = s.conn.execute("SELECT stage_key FROM stage_def WHERE id = ?", (fresh,)).fetchone()[0]
    assert key == "stage_3", "a key used by ANY version is never handed out again"
    # an explicit key may deliberately re-use the retired stage's identity
    wd.add_stage(s, v2, "אותו שלב", stage_key="stage_2")
    assert wd.diff_versions(s.conn, built.version_id, v2).stage("stage_2").status == "changed"


def test_a_draft_cloned_from_a_definition_with_instances_never_touches_the_pinned_version(s):
    built = build_experiments(s, "הצמדה", publish=True)
    stamp = store.now()
    project = store.insert(s, "project", store.add_norm({"name": "פרויקט הצמדה"}), kind="project")
    s.conn.execute(
        "INSERT INTO workflow_instance (uid, project_id, version_id, started_at, created_at, updated_at) "
        "VALUES ('inst1', ?, ?, ?, ?, ?)", (project, built.version_id, stamp, stamp, stamp),
    )
    frozen = raw_snapshot(s.conn, built.version_id)
    for round_ in range(3):
        draft = wd.ensure_draft(s, built.definition_id)
        wd.update_stage(s, stage_by_key(s.conn, draft, "goal"), name=f"שם {round_}", duration_days=round_ + 11)
        wd.add_gate(s, stage_by_key(s.conn, draft, "design"), f"שער {round_}")
        wd.publish_draft(s, built.definition_id)
        assert raw_snapshot(s.conn, built.version_id) == frozen
    info = wd.get_definition(s.conn, built.definition_id)
    assert (info.instance_count, info.version_count, info.published_version_no) == (1, 4, 4)
    assert s.conn.execute("SELECT version_id FROM workflow_instance").fetchone()[0] == built.version_id


# ==================================================================================================== validation oracle


def oracle_problems(conn, version_id: int) -> list[tuple[str, str | None]]:
    """The publish rules of the spec re-derived from raw rows (no code shared with workflow_defs_validate)."""
    stages = conn.execute(
        "SELECT id, stage_key, name, is_optional, is_initial, is_terminal FROM stage_def WHERE version_id = ? "
        "ORDER BY position, id", (version_id,)).fetchall()
    if not stages:
        return [("no_stages", None)]
    pos = {r["id"]: i for i, r in enumerate(stages)}
    trans = conn.execute("SELECT from_stage_id f, to_stage_id t, kind k FROM transition_def WHERE version_id = ?", (version_id,)).fetchall()
    out: list[tuple[str, str | None]] = []
    initial = [r for r in stages if r["is_initial"]]
    if not initial:
        out.append(("no_initial_stage", None))
    out += [("initial_stage_optional", r["stage_key"]) for r in initial if r["is_optional"]]
    seen: dict[str, str] = {}
    for r in stages:
        if seen.setdefault(store.norm(r["name"]), r["stage_key"]) != r["stage_key"]:
            out.append(("duplicate_stage_name", r["stage_key"]))
    if initial:
        reach, todo = {initial[0]["id"]}, [initial[0]["id"]]
        while todo:
            cur = todo.pop()
            for x in trans:
                if x["f"] == cur and x["t"] not in reach:
                    reach.add(x["t"])
                    todo.append(x["t"])
        out += [("unreachable_stage", r["stage_key"]) for r in stages if r["id"] not in reach]
    forward = {"advance", "skip", "branch"}
    out += [("dead_end_stage", r["stage_key"]) for r in stages
            if not r["is_terminal"] and not any(x["f"] == r["id"] and x["k"] in forward for x in trans)]
    for x in trans:
        a, b = pos[x["f"]], pos[x["t"]]
        key = stages[a]["stage_key"]
        if x["k"] in forward:
            if stages[a]["is_terminal"]:
                out.append(("terminal_has_forward", key))
            if b <= a:
                out.append(("transition_not_forward", key))
            elif x["k"] == "skip":
                between = stages[a + 1:b]
                if not between:
                    out.append(("skip_skips_nothing", key))
                elif any(not r["is_optional"] for r in between):
                    out.append(("skip_over_required", key))
        else:
            if b > a:
                out.append(("rework_target_not_earlier", key))
            if x["k"] == "reopen" and not stages[a]["is_terminal"]:
                out.append(("reopen_from_non_terminal", key))
    for r in conn.execute(
        "SELECT s.stage_key FROM stage_def s WHERE s.version_id = ? AND EXISTS (SELECT 1 FROM gate_def g WHERE g.stage_id = s.id "
        "AND g.kind = 'deliverable') AND NOT EXISTS (SELECT 1 FROM deliverable_def d WHERE d.stage_id = s.id)", (version_id,)):
        out.append(("deliverable_gate_empty", r[0]))
    for r in conn.execute(
        "SELECT s.stage_key FROM stage_required_field q JOIN stage_def s ON s.id = q.stage_id JOIN field_definition f "
        "ON f.id = q.field_id WHERE s.version_id = ? AND f.archived_at IS NOT NULL", (version_id,)):
        out.append(("required_field_archived", r[0]))
    return out


@pytest.mark.parametrize("seed", range(12))
def test_validate_draft_agrees_with_an_independent_rule_oracle_on_random_graphs(s, seed):
    rng = random.Random(seed)
    type_id, fields = make_work_type(s, f"סוג {seed}", ("aa", "bb"))
    for round_ in range(25):
        s.conn.execute("UPDATE field_definition SET archived_at = NULL WHERE id = ?", (fields["aa"],))
        did = wd.create_definition(s, f"גרף {seed}-{round_}")
        v = wd.ensure_draft(s, did)
        n = rng.randint(1, 6)
        ids = [
            wd.add_stage(s, v, f"שלב {i}" if rng.random() < 0.9 else "שלב 0", is_optional=rng.random() < 0.4,
                         is_terminal=rng.random() < 0.3, is_initial=(i == 0) if rng.random() < 0.9 else rng.random() < 0.3)
            for i in range(n)
        ]
        for _ in range(rng.randint(0, 9)):
            try:
                wd.add_transition(s, rng.choice(ids), rng.choice(ids), rng.choice(KINDS[:5]))
            except ValidationError:
                pass
        for st in ids:
            if rng.random() < 0.2:
                wd.add_gate(s, st, "שער", kind="deliverable")
            if rng.random() < 0.1:
                wd.add_deliverable(s, st, "תוצר")
            if rng.random() < 0.15:
                wd.add_required_field(s, st, fields["aa"])
        if rng.random() < 0.3:
            s.conn.execute("UPDATE field_definition SET archived_at = ? WHERE id = ?", ("2026-01-01T00:00:00Z", fields["aa"]))
        got = sorted((p.code, p.stage_key) for p in wd.validate_draft(s.conn, v))
        want = sorted(oracle_problems(s.conn, v), key=lambda x: (x[0], x[1] or ""))
        assert sorted(got, key=lambda x: (x[0], x[1] or "")) == want, (seed, round_)
        if not want:
            wd.publish_draft(s, did)
        else:
            with pytest.raises(wd.DraftInvalidError) as err:
                wd.publish_draft(s, did)
            assert len(err.value.problems) == len(want)
            assert wd.get_version(s.conn, v).status == "draft"


def test_archiving_a_required_field_after_publication_blocks_only_the_next_publication(s):
    type_id, fields = make_work_type(s, "סוג שדות", ("aa", "bb"))
    built = make_linear(s, "שדות")
    first = next(iter(built.stages.values()))
    wd.set_required_fields(s, first, list(fields.values()))
    wd.publish_draft(s, built.definition_id)
    wt.archive_field(s, fields["aa"])
    published = raw_snapshot(s.conn, built.version_id)
    assert [p.code for p in wd.validate_draft(s.conn, built.version_id)] == ["required_field_archived"]  # honest report
    draft = wd.ensure_draft(s, built.definition_id)
    err = refuses("wf_draft_invalid", wd.publish_draft, s, built.definition_id)
    assert [p.code for p in err.problems] == ["required_field_archived"]
    assert "שדה" in err.problems[0].message()
    wd.remove_required_field(s, stage_by_key(s.conn, draft, next(iter(built.stages))), fields["aa"])
    assert wd.publish_draft(s, built.definition_id) == draft
    assert raw_snapshot(s.conn, built.version_id) == published
    diff = wd.diff_versions(s.conn, built.version_id, draft)
    assert [(i.status, i.ref) for i in diff.stage(next(iter(built.stages))).required_fields] == [("removed", "aa")]


def test_duplicated_definitions_share_nothing_with_their_source(s):
    built = build_experiments(s, "מקור", publish=True)
    copy_id = wd.duplicate_definition(s, built.definition_id, "עותק עצמאי")
    copy_draft = wd.draft_version(s.conn, copy_id).id
    source_lineages = {r[0].split("~")[0] for t_ in ("stage_def", "gate_def", "deliverable_def", "step_template", "transition_def")
                       for r in s.conn.execute(f"SELECT uid FROM {t_} WHERE version_id = ?", (built.version_id,))}  # noqa: S608
    copy_lineages = {r[0].split("~")[0] for t_ in ("stage_def", "gate_def", "deliverable_def", "step_template", "transition_def")
                     for r in s.conn.execute(f"SELECT uid FROM {t_} WHERE version_id = ?", (copy_draft,))}  # noqa: S608
    assert source_lineages and copy_lineages and not (source_lineages & copy_lineages)
    frozen = raw_snapshot(s.conn, built.version_id)
    wd.remove_stage(s, stage_by_key(s.conn, copy_draft, "summarize"))
    wd.update_stage(s, stage_by_key(s.conn, copy_draft, "goal"), name="שונה בעותק")
    assert raw_snapshot(s.conn, built.version_id) == frozen
    assert wd.validate_draft(s.conn, copy_draft)  # the edited copy is no longer publishable ...
    wd.archive_definition(s, built.definition_id)
    assert wd.get_definition(s.conn, copy_id).name == "עותק עצמאי" and not wd.get_definition(s.conn, copy_id).archived


# ==================================================================================================== read-only


def test_read_only_sessions_refuse_every_mutator_and_the_importer_before_looking_at_arguments(ro_session):
    ro = ro_session
    garbage = object()
    for name in wd.MUTATORS:
        fn = getattr(wd, name)
        with pytest.raises(ReadOnlyWorkspace):
            fn(ro, garbage, garbage, garbage)  # arguments are never inspected before the session check
    with pytest.raises(ReadOnlyWorkspace):
        import_definition(ro, garbage)
    assert wd.list_definitions(ro.conn) == [] or isinstance(wd.list_definitions(ro.conn), list)
    assert not ro.conn.in_transaction


def test_reads_never_write_even_when_they_refuse(ro_session):
    ro = ro_session
    before = whole_world(ro.conn)
    for call in (lambda: wd.get_definition(ro.conn, 12345), lambda: wd.describe_version(ro.conn, 12345),
                 lambda: wd.validate_draft(ro.conn, 12345), lambda: wd.diff_versions(ro.conn, 1, 2),
                 lambda: wio.export_definition(ro.conn, 12345), lambda: wd.unique_definition_name(ro.conn, "x")):
        try:
            call()
        except ValidationError:
            pass
    assert whole_world(ro.conn) == before


# ==================================================================================================== raw SQL attacks


def test_raw_cascade_delete_of_a_definition_with_a_published_version_is_blocked_and_leaves_everything(s):
    built = build_experiments(s, "מחיקה", publish=True)
    before = whole_world(s.conn)
    with pytest.raises(sqlite3.IntegrityError):
        s.conn.execute("DELETE FROM workflow_definition WHERE id = ?", (built.definition_id,))
    assert whole_world(s.conn) == before
    assert not s.conn.in_transaction


def test_raw_sql_cannot_smuggle_a_stage_into_a_published_version_through_a_reparent(s):
    built = build_experiments(s, "הברחה", publish=True)
    draft = wd.ensure_draft(s, built.definition_id)
    sid = stage_by_key(s.conn, draft, "goal")
    before = whole_world(s.conn)
    with pytest.raises(sqlite3.IntegrityError, match="version_immutable"):
        s.conn.execute("UPDATE stage_def SET version_id = ? WHERE id = ?", (built.version_id, sid))
    with pytest.raises(sqlite3.IntegrityError, match="version_immutable"):
        s.conn.execute("INSERT INTO stage_required_field (stage_id, field_id) SELECT ?, id FROM field_definition LIMIT 1",
                       (stage_by_key(s.conn, built.version_id, "goal"),))
    assert whole_world(s.conn) == before


def test_raw_rows_that_slip_past_the_weak_schema_checks_are_reported_not_crashed_on(s):
    """A file written by another tool can hold rows the schema now refuses (malformed key, whitespace-only name); every reader must still cope."""
    built = make_linear(s, "גולמי")
    draft = built.version_id
    s.conn.execute("PRAGMA ignore_check_constraints=ON")  # the schema now refuses both rows; a file written by another tool may hold them
    try:
        s.conn.execute(
            "INSERT INTO stage_def (uid, version_id, stage_key, name, position) VALUES ('rawa', ?, 'ab c!', 'ש', 9)", (draft,)
        )
        s.conn.execute(
            "INSERT INTO stage_def (uid, version_id, stage_key, name, position) VALUES ('rawb', ?, 'zz', ?, 10)", (draft, "\u2003\u2003")
        )
    finally:
        s.conn.execute("PRAGMA ignore_check_constraints=OFF")
    codes = {p.code for p in wd.validate_draft(s.conn, draft)}
    assert {"bad_stage_key", "empty_name"} <= codes
    for p in wd.validate_draft(s.conn, draft):
        assert p.message() and "{" not in p.message()
    refuses("wf_draft_invalid", wd.publish_draft, s, built.definition_id)
    wd.describe_version(s.conn, draft)
    wd.diff_versions(s.conn, draft, draft)
    try:
        wio.dump_yaml(wio.export_definition(s.conn, built.definition_id))
    except ValidationError as err:  # refusing is acceptable, a crash is not
        assert err.code in {"invalid_value", "wf_import_too_large"}


def test_keyword_arguments_can_never_smuggle_sql_through_the_update_functions(s):
    built = build_experiments(s, "הזרקה")
    stage = built.stages["goal"]
    gate = s.conn.execute("SELECT id FROM gate_def LIMIT 1").fetchone()[0]
    deliverable = s.conn.execute("SELECT id FROM deliverable_def LIMIT 1").fetchone()[0]
    step = s.conn.execute("SELECT id FROM step_template LIMIT 1").fetchone()[0]
    transition = s.conn.execute("SELECT id FROM transition_def LIMIT 1").fetchone()[0]
    evil = {"name = 'x'; DROP TABLE stage_def; --": 1, "id": 7, "version_id": 1, "stage_id": 1, "uid": "x", "position": 3}
    before = whole_world(s.conn)
    for fn, row in ((wd.update_stage, stage), (wd.update_gate, gate), (wd.update_deliverable, deliverable),
                    (wd.update_step_template, step), (wd.update_transition, transition)):
        for key, value in evil.items():
            with pytest.raises((ValueError, ValidationError, TypeError)):
                fn(s, row, **{key: value})
    with pytest.raises(TypeError):
        wd.update_definition(s, built.definition_id, **{"archived_at": None})
    with pytest.raises(TypeError):
        wd.update_definition(s, built.definition_id, **{"is_builtin": True})
    assert whole_world(s.conn) == before
    assert s.conn.execute("SELECT COUNT(*) FROM stage_def").fetchone()[0] == 8


# ==================================================================================================== catalog / messages

LATIN = re.compile(r"[A-Za-z]")
ISOLATED = re.compile("\u2066.*?\u2069", re.DOTALL)


def hebrew_only(message: str) -> bool:
    return not LATIN.search(ISOLATED.sub("", message))


def test_every_refusal_the_builder_can_give_is_a_real_hebrew_message(s):
    built = build_experiments(s, "הודעות", publish=True)
    draft = wd.ensure_draft(s, built.definition_id)
    st = stage_by_key(s.conn, draft, "goal")
    pub_stage = stage_by_key(s.conn, built.version_id, "goal")
    other = make_linear(s, "אחר")
    calls = [
        lambda: wd.create_definition(s, ""), lambda: wd.create_definition(s, "x" * 201),
        lambda: wd.create_definition(s, "הודעות"), lambda: wd.create_definition(s, "a\x00"),
        lambda: wd.add_stage(s, built.version_id, "ש"), lambda: wd.add_stage(s, draft, "ש", stage_key="Bad Key"),
        lambda: wd.add_stage(s, draft, "ש", stage_key="goal"), lambda: wd.add_stage(s, draft, "ש", duration_days=-1),
        lambda: wd.add_stage(s, draft, "ש", color="red"), lambda: wd.add_stage(s, draft, "ש", position=99),
        lambda: wd.add_transition(s, st, st, "advance"), lambda: wd.add_transition(s, st, pub_stage, "advance"),
        lambda: wd.add_transition(s, st, stage_by_key(s.conn, draft, "design"), "advance"),
        lambda: wd.add_transition(s, st, next(iter(other.stages.values())), "branch"),
        lambda: wd.add_gate(s, st, "ש", kind="nonsense"), lambda: wd.add_step_template(s, st, "ש", weight=0),
        lambda: wd.add_required_field(s, st, 999999), lambda: wd.remove_required_field(s, st, 999999),
        lambda: wd.update_stage(s, pub_stage, name="x"), lambda: wd.discard_draft(s, other.definition_id + 999),
        lambda: wd.publish_draft(s, built.definition_id, notes="x" * 6000),
        lambda: wd.diff_versions(s.conn, built.version_id, other.version_id),
        lambda: wd.describe_version(s.conn, 999999), lambda: wd.publish_draft(s, wd.create_definition(s, "ריק לגמרי")),
        lambda: wio.validate_template({}), lambda: wio.validate_template({"format": "x"}),
        lambda: load_yaml("a: [1"), lambda: load_yaml("a: &x 1\nb: *x"), lambda: load_yaml("a: !!python/object:os.system x"),
        lambda: load_yaml("a: 1\n---\nb: 2"), lambda: load_yaml(b"\xff\xfe"), lambda: load_yaml("a: 1\na: 2"),
        lambda: load_yaml("x" * (wio.MAX_BYTES + 1)),
    ]
    seen = set()
    for call in calls:
        with pytest.raises(RMError) as err:
            call()
        code = err.value.code
        seen.add(code)
        message = err.value.user_message()
        assert f"error.{code}" in STRINGS, code
        assert message != t("error.unexpected"), f"{code} falls back to the generic message"
        assert hebrew_only(message), (code, message)
    assert len(seen) >= 14, seen


def test_problem_messages_for_names_with_braces_and_latin_are_not_reinterpreted(s):
    built = make_linear(s, "{stage} {0} %s", ("{other}", "{kind}", "{what}"))
    ids = list(built.stages.values())
    wd.add_transition(s, ids[0], ids[2], "skip")  # skips a required stage
    problems = wd.validate_draft(s.conn, built.version_id)
    assert [p.code for p in problems] == ["skip_skips_nothing"] or any(p.code == "skip_over_required" for p in problems)
    for p in problems:
        text = p.message()
        assert "{other}" in text or "{kind}" in text or "{what}" in text or "{" not in text
    with pytest.raises(wd.DraftInvalidError) as err:
        wd.publish_draft(s, built.definition_id)
    assert err.value.user_message()


# ==================================================================================================== importer: hostile text


def doc(**stage_extra) -> str:
    extra = "".join(f"  {k}: {v}\n" for k, v in stage_extra.items())
    return f"format: researchmanager.workflow\nschema_version: 1\nname: n\nstages:\n- key: ab\n  name: x\n{extra}"


HOSTILE = {
    "tag-handle-os-system": lambda: "%TAG !e! tag:yaml.org,2002:\n---\n!e!python/object/apply:os.system [echo]\n",
    "tag-handle-on-value": lambda: "%TAG !! tag:example.com,2000:\n---\nformat: !!python/name:os.system x\n",
    "python-new": lambda: "!!python/object/new:os.system [echo hi]",
    "tag-on-complex-key": lambda: "? !!python/tuple [a]\n: b\n",
    "anchor-alias": lambda: "a: &x [1]\nb: [*x, *x]\n",
    "merge-key": lambda: "<<: {a: 1}\n",
    "verbatim-tag": lambda: "a: !<tag:yaml.org,2002:python/object> {}\n",
    "deep-flow-sequences": lambda: "[" * 200_000,
    "deep-flow-mappings": lambda: "{" * 50_000 + "}" * 50_000,
    "deep-block-mappings": lambda: "a:\n" + "".join(" " * i + "k:\n" for i in range(1, 40)),
    "wide-block-sequence": lambda: "- " * 300_000,
    "control-bytes": lambda: "\x00\x01\x02",
    "bell-character": lambda: "a: \x07bell",
    "noncharacter": lambda: "key: \ufffe",
    "empty-documents": lambda: "---\n---\n",
    "two-documents": lambda: "a: 1\n...\n---\nb: 2\n",
}


@pytest.mark.parametrize("name", sorted(HOSTILE))
def test_malicious_documents_fail_fast_with_a_clean_error(name):
    text = HOSTILE[name]()
    started = time.perf_counter()
    with pytest.raises(WorkflowImportError) as err:
        load_yaml(text)
    assert time.perf_counter() - started < 5
    assert err.value.code in {"wf_import_unsafe", "wf_import_too_complex", "wf_import_unreadable", "wf_import_too_large"}
    assert hebrew_only(err.value.user_message())


def test_python_int_digit_limit_is_a_clean_unreadable_error():
    with pytest.raises(WorkflowImportError) as err:
        load_yaml(doc(duration_days="9" * 5000))
    assert err.value.code == "wf_import_unreadable"


def test_hex_octal_and_sexagesimal_literals_never_slip_in_as_floats_or_strings():
    for literal in ("0x10", "010", "1_0", "1:30", "+5", ".5", "1e2", "5."):
        data = load_yaml(doc(duration_days=literal))
        value = data["stages"][0]["duration_days"]
        if isinstance(value, int) and not isinstance(value, bool):
            validate_template(data)
        else:
            with pytest.raises(WorkflowImportError):
                validate_template(data)


# ==================================================================================================== KNOWN DEFECTS


def test_KNOWN_DEFECT_removing_a_stage_leaves_gaps_in_the_positions_of_other_stages_transitions(s):
    """Module docstring: positions are dense 1-based per parent and 'the services renumber after every add/move/remove'.

    remove_stage cascades the transitions that ENTER the removed stage, but only compacts the stages themselves."""
    built = make_linear(s, "צפיפות", ("א", "ב", "ג", "ד"))
    a, b, c, d = built.stages.values()
    wd.add_transition(s, a, c, "skip")
    wd.add_transition(s, a, d, "skip")
    wd.remove_stage(s, b)  # a>b (position 1) disappears together with b
    positions = [r[0] for r in s.conn.execute("SELECT position FROM transition_def WHERE from_stage_id = ? ORDER BY position, id", (a,))]
    assert positions == list(range(1, len(positions) + 1)), positions


def test_KNOWN_DEFECT_generated_stage_key_can_exceed_the_64_character_key_pattern(s):
    """An explicit key of the maximum legal length ending in digits makes the NEXT generated key 65 characters long,
    which the service itself would refuse as 'wf_bad_stage_key' (and validate_draft reports as bad_stage_key)."""
    built = make_linear(s, "מפתח ארוך", ("א",))
    longest = "stage_" + "9" * 58
    assert wd.STAGE_KEY_RE.fullmatch(longest)
    wd.add_stage(s, built.version_id, "ארוך", stage_key=longest)
    try:
        new_id = wd.add_stage(s, built.version_id, "הבא")
    except ValidationError:
        return  # refusing cleanly would also be acceptable
    key = s.conn.execute("SELECT stage_key FROM stage_def WHERE id = ?", (new_id,)).fetchone()[0]
    assert wd.STAGE_KEY_RE.fullmatch(key), f"generated key {key!r} has {len(key)} characters"


@pytest.mark.parametrize(
    "text",
    [
        "ראו https://wiki.example.org/protocol",
        "הנתיב C:\\Data\\raw",
        "יחס A:/B",
        "file:///protocols/p1.pdf",
        "../shared/template",
        "\\\\labserver\\protocols",
    ],
)
def test_KNOWN_DEFECT_text_the_builder_accepts_must_survive_export_and_import(s, text):
    """dump_yaml promises 'an export can always be imported again' and the spec requires an export -> import round
    trip; the importer refuses path-like text that the builder happily stores, so such a definition cannot travel."""
    built = make_linear(s, "מסע", ("א", "ב"))
    try:
        wd.update_stage(s, next(iter(built.stages.values())), description=text)
    except ValidationError:
        return  # the builder refusing the text up front would be the other consistent answer
    data = wio.export_definition(s.conn, built.definition_id)
    imported = import_definition(s, load_yaml(wio.dump_yaml(data)), require_publishable=False)
    assert wio.export_definition(s.conn, imported.definition_id)["stages"] == data["stages"]


@pytest.mark.parametrize("text", ["//server/share/x", "קובץ:C:\\secret\\x", "שלבC:\\x"])
def test_KNOWN_DEFECT_path_like_text_is_refused_consistently(text):
    """'//server/share' is a UNC path on Windows exactly like '\\\\server\\share' (which IS refused); a drive path glued to a
    Hebrew word is just as path-like as one preceded by a space."""
    data = {"format": wio.FORMAT_ID, "schema_version": 1, "name": "n", "stages": [{"key": "ab", "name": "x", "description": text}]}
    with pytest.raises(WorkflowImportError) as err:
        validate_template(data)
    assert err.value.code == "wf_import_unsafe"


@pytest.mark.parametrize("blank", ["\u200b", "\u200e", "\u200f", "\u200c\u200d", "\u2060", "\ufeff", "\u200f\u200e\u200f"])
def test_KNOWN_DEFECT_names_made_only_of_invisible_characters_are_refused(s, blank):
    """Spec/validation: names must not be empty. A name of zero-width or direction marks (typical copy-paste
    residue in RTL text) is empty to the eye but passes both the service and the database check."""
    with pytest.raises(ValidationError):
        wd.create_definition(s, blank)
    built = make_linear(s, "ריק")
    with pytest.raises(ValidationError):
        wd.add_stage(s, built.version_id, blank)
    with pytest.raises(ValidationError):
        wd.add_gate(s, next(iter(built.stages.values())), blank)


def test_KNOWN_DEFECT_names_that_differ_only_by_invisible_marks_are_the_same_name(s):
    """'names unique among live': two definitions that look identical in every list must not be allowed."""
    wd.create_definition(s, "ניסוי")
    for twin in ("ניסוי\u200f", "\u200eניסוי", "ני\u200bסוי", "ניסוי\ufeff"):
        refuses("duplicate_name", wd.create_definition, s, twin)


def test_KNOWN_DEFECT_required_field_of_an_archived_work_type_is_refused(s):
    """The importer says 'archived ones are not assignable' and skips such fields; the builder (and validate_draft)
    let the same field be required, so the two entry points disagree about what an archived work type may do."""
    type_id, fields = make_work_type(s, "סוג בארכיון", ("alpha",))
    built = make_linear(s, "שדה בארכיון")
    wt.archive_work_type(s, type_id)
    refuses("archived_ref", wd.add_required_field, s, next(iter(built.stages.values())), fields["alpha"])


@pytest.mark.parametrize(
    "weight",
    [pytest.param(10**400, id="400-digit"), pytest.param(2**1024, id="just-above-float-range"),
     pytest.param(-(10**400), id="negative-400-digit")],
)
def test_KNOWN_DEFECT_huge_integer_step_weight_is_refused_cleanly_by_the_builder(s, weight):
    built = make_linear(s, "משקל")
    stage = next(iter(built.stages.values()))
    refuses("invalid_value", wd.add_step_template, s, stage, "צעד", weight=weight)
    step = wd.add_step_template(s, stage, "צעד תקין", weight=1)
    refuses("invalid_value", wd.update_step_template, s, step, weight=weight)


def test_KNOWN_DEFECT_huge_integer_weight_in_a_template_is_a_clean_import_error(s):
    """A 400-digit integer is a perfectly parseable YAML scalar (Python's limit is 4300 digits); math.isfinite() then
    raises OverflowError, which escapes both validate_template and import_definition instead of WorkflowImportError."""
    data = load_yaml(doc() + "  steps:\n  - name: s\n    weight: " + "9" * 400 + "\n")
    with pytest.raises(WorkflowImportError) as err:
        validate_template(data)
    assert err.value.code == "wf_import_schema"
    before = row_counts(s.conn)
    with pytest.raises(WorkflowImportError):
        import_definition(s, data, require_publishable=False)
    assert row_counts(s.conn) == before


def test_KNOWN_DEFECT_import_error_messages_do_not_echo_an_unbounded_untrusted_key(s):
    """The path of a refusal contains the offending (attacker chosen, up to 2 MB) key verbatim; the Hebrew message
    shown to the user then contains all of it."""
    hostile = "x" * 100_000
    data = {"format": wio.FORMAT_ID, "schema_version": 1, "name": "n", "stages": [], hostile: 1}
    with pytest.raises(WorkflowImportError) as err:
        validate_template(data)
    assert len(err.value.user_message()) < 2_000
