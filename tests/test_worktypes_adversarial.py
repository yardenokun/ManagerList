"""Adversarial review of core/worktypes.py (work types, custom fields, values).

Written by an independent reviewer who did not write the implementation. Tests that PASS pin behaviour that was
attacked and held. Tests that FAIL today each prove one defect (see the docstrings: "DEFECT"). The three
former ``xfail`` gaps that lived in the schema (malformed field keys, deletable choices, mutable choice key/field)
were closed by the foundation work in m0002 and are now ordinary tests.
"""

from __future__ import annotations

import hashlib
import inspect
import json
import random
import sqlite3
from datetime import date

import pytest
from helpers_worktypes import (
    audit_count,
    audit_rows,
    changes_of,
    make_choice_field,
    make_field,
    make_person,
    make_project,
    make_task,
    make_type,
    refuses,
    unique,
)

from researchmanager.core import store
from researchmanager.core import workspace as ws
from researchmanager.core import worktypes as wt
from researchmanager.errors import RMError, ReadOnlyWorkspace, ValidationError

INT64_MAX = 2**63 - 1


@pytest.fixture(scope="module")
def shared(tmp_path_factory):
    """One writable, unseeded workspace for the module; every test works on its own types and records."""
    path = tmp_path_factory.mktemp("wt_adversarial") / "adversarial.rmdb"
    ws.create_workspace(path, "ביקורת", actor="tester", seed=None)
    session = ws.open_workspace(path, read_only=False, actor="בודק")
    yield session
    session.close()


def _values(session, kind, entity):
    return wt.get_values(session.conn, kind, entity)


# ====================================================================================================== defects


@pytest.mark.parametrize("rules", [{"min": 10**400}, {"max": -(10**400)}, {"min": -(10**400), "max": 10**400}])
def test_defect_number_rules_beyond_float_range_are_a_validation_error(shared, rules):
    """DEFECT: ``math.isfinite(10**400)`` raises OverflowError, which leaks out of normalize_rules / create_field /
    update_field instead of ``worktype_field_rules_invalid`` (a JSON template import can contain such a number)."""
    with refuses("worktype_field_rules_invalid"):
        wt.normalize_rules("number", rules)
    type_id = make_type(shared)
    with refuses("worktype_field_rules_invalid"):
        make_field(shared, type_id, "number", rules=rules)
    field = make_field(shared, type_id, "number")
    with refuses("worktype_field_rules_invalid"):
        wt.update_field(shared, field, rules=rules)


@pytest.mark.parametrize("data_type", ["person", "resource"])
def test_defect_ids_beyond_the_database_integer_range_are_a_validation_error(shared, data_type):
    """DEFECT: 2**63 passes the positive-int check, then the sqlite3 driver raises OverflowError (not an RMError).
    The largest storable id must keep working."""
    type_id = make_type(shared)
    field = make_field(shared, type_id, data_type)
    task = make_task(shared, type_id)
    if data_type == "resource":
        wt.set_values(shared, "task", task, {field: INT64_MAX})
        assert _values(shared, "task", task) == {field: INT64_MAX}
        wt.set_values(shared, "task", task, {field: None})
    before = audit_count(shared.conn)
    with pytest.raises(ValidationError):
        wt.set_values(shared, "task", task, {field: 2**63})
    assert _values(shared, "task", task) == {}
    assert audit_count(shared.conn) == before


def test_defect_a_default_that_can_never_be_stored_is_refused_up_front(shared):
    """DEFECT: create_field accepts the resource default 2**63, but apply_defaults/set_values then raise
    OverflowError for every record of the type. Either the default is refused or applying it must not crash."""
    type_id = make_type(shared)
    try:
        make_field(shared, type_id, "resource", default=2**63)
    except ValidationError:
        return
    task = make_task(shared, type_id)
    wt.apply_defaults(shared, "task", task)  # must not raise OverflowError


@pytest.mark.parametrize(
    "call",
    [
        lambda s, ctx: wt.get_work_type(s.conn, 2**70),
        lambda s, ctx: wt.usage_counts(s.conn, 2**70),
        lambda s, ctx: wt.describe_fields(s.conn, 2**70),
        lambda s, ctx: wt.get_field(s.conn, 2**70),
        lambda s, ctx: wt.list_choices(s.conn, 2**70),
        lambda s, ctx: wt.entity_fields(s.conn, "task", 2**70),
        lambda s, ctx: wt.get_values(s.conn, "task", 2**70),
        lambda s, ctx: wt.missing_required(s.conn, "task", ctx["task"], [2**70]),
        lambda s, ctx: wt.create_field(s, 2**70, "x", "text"),
        lambda s, ctx: wt.update_field(s, 2**70, label="x"),
        lambda s, ctx: wt.archive_work_type(s, 2**70),
        lambda s, ctx: wt.set_values(s, "task", ctx["task"], {2**70: 1}),
        lambda s, ctx: wt.set_default_workflow(s, ctx["type"], 2**70),
    ],
    ids=[
        "get_work_type", "usage_counts", "describe_fields", "get_field", "list_choices", "entity_fields",
        "get_values", "missing_required", "create_field", "update_field", "archive_work_type",
        "set_values_field_ref", "set_default_workflow",
    ],
)  # fmt: skip
def test_defect_ids_beyond_the_database_integer_range_mean_not_found(shared, call):
    """DEFECT: every lookup by an id above 2**63-1 leaks the driver's OverflowError instead of a Hebrew-mapped
    ValidationError (entity_not_found / fieldvalue_unknown_field)."""
    type_id = make_type(shared)
    ctx = {"type": type_id, "task": make_task(shared, type_id)}
    with pytest.raises(ValidationError):
        call(shared, ctx)


@pytest.mark.parametrize(
    "call",
    [
        lambda s, ctx: wt.create_work_type(s, "סוג\ud800"),
        lambda s, ctx: wt.create_work_type(s, unique(), description="\ud800"),
        lambda s, ctx: wt.update_work_type(s, ctx["type"], name="\ud800x"),
        lambda s, ctx: wt.create_field(s, ctx["type"], "שדה\ud800", "text"),
        lambda s, ctx: wt.create_field(s, ctx["type"], unique("שדה"), "text", help_text="\ud800"),
        lambda s, ctx: wt.create_field(s, ctx["type"], unique("שדה"), "number", unit="\ud800"),
        lambda s, ctx: wt.add_choice(s, ctx["choice_field"], "\ud800"),
        lambda s, ctx: wt.set_values(s, "task", ctx["task"], {ctx["text"]: "ab\ud800"}),
        lambda s, ctx: wt.set_values(s, "task", ctx["task"], {ctx["longtext"]: "\ud800"}),
    ],
    ids=[
        "type_name", "type_description", "rename_type", "field_label", "help_text", "unit", "choice_label",
        "text_value", "longtext_value",
    ],
)  # fmt: skip
def test_defect_lone_surrogates_are_refused_not_leaked(shared, call):
    """DEFECT: NUL is refused but a lone UTF-16 surrogate (what a Qt clipboard string can carry) reaches the sqlite3
    driver and raises UnicodeEncodeError from every text entry point. It must be a ValidationError, with no write."""
    type_id = make_type(shared)
    choice_field = make_field(shared, type_id, "choice")
    ctx = {
        "type": type_id,
        "task": make_task(shared, type_id),
        "choice_field": choice_field,
        "text": make_field(shared, type_id, "text"),
        "longtext": make_field(shared, type_id, "longtext"),
    }
    types_before = len(wt.list_work_types(shared.conn, include_archived=True))
    audit_before = audit_count(shared.conn)
    with pytest.raises(ValidationError):
        call(shared, ctx)
    assert len(wt.list_work_types(shared.conn, include_archived=True)) == types_before
    assert audit_count(shared.conn) == audit_before
    assert _values(shared, "task", ctx["task"]) == {}


def test_defect_field_specs_are_not_hashable(shared):
    """DEFECT: FieldSpec is a frozen dataclass (so Python generates __hash__) but holds a mappingproxy, so
    hash(spec) raises TypeError. Generated forms naturally key widgets by spec (``{spec: widget}``, ``set(specs)``)."""
    type_id = make_type(shared)
    field, ids = make_choice_field(shared, type_id)
    make_field(shared, type_id, "number", rules={"min": 1})
    specs = wt.describe_fields(shared.conn, type_id)
    for spec in specs:
        for choice in spec.choices:
            hash(choice)  # ChoiceSpec is fine
    assert len({*specs}) == len(specs)
    assert {spec: spec.label for spec in specs}


@pytest.mark.parametrize(
    "stored_rules",
    ["[1, 2]", '"text"', "5", "null", '{"min": "abc"}', '{"max": [1]}', '{"max_length": "abc"}'],
)
@pytest.mark.parametrize("data_type", ["number", "text", "date"])
def test_defect_valid_json_but_malformed_rules_do_not_crash_the_readers(shared, data_type, stored_rules):
    """DEFECT (fixed in the readers; the schema now also requires an object): the seed / template import write
    rules_json directly (the module docstring says so). A row holding e.g. ``[1, 2]`` made describe_fields raise a
    raw TypeError ('mappingproxy() argument must be a mapping'), which took every form and set_values of the whole
    type down; ``{"min": "abc"}`` raised TypeError from set_values. A reader must ignore it or raise an RMError.
    m0002 refuses a non-object ``rules_json`` on insert, so the row is written with the CHECK constraints switched
    off: what a damaged or foreign file can hold is still something the readers must survive."""
    type_id = make_type(shared)
    shared.conn.execute("PRAGMA ignore_check_constraints=ON")
    try:
        field = store.insert(
            shared,
            "field_definition",
            {
                "work_type_id": type_id, "key": "bad_rules", "label": "שדה פגום", "data_type": data_type,
                "rules_json": stored_rules, "position": 1,
            },
            kind="field_definition",
        )  # fmt: skip
    finally:
        shared.conn.execute("PRAGMA ignore_check_constraints=OFF")
    task = make_task(shared, type_id)
    sample = {"number": "5", "text": "abc", "date": "2024-01-01"}[data_type]
    for action in (
        lambda: wt.describe_fields(shared.conn, type_id),
        lambda: wt.get_field(shared.conn, field),
        lambda: wt.default_values(shared.conn, type_id),
        lambda: wt.set_values(shared, "task", task, {field: sample}),
    ):
        try:
            action()
        except RMError:
            pass  # a domain error the UI can show is acceptable; TypeError / ValueError / AttributeError is not


def test_defect_a_bool_is_not_an_entity_id(bare_session):
    """DEFECT: ``True`` is accepted as entity id 1 (isinstance(True, int)), so set_values silently edits task #1.
    Everywhere else the module rejects bool ids (_int_id)."""
    type_id = make_type(bare_session)
    field = make_field(bare_session, type_id, "text")
    task = make_task(bare_session, type_id)
    assert task == 1
    with pytest.raises(ValidationError):
        wt.set_values(bare_session, "task", True, {field: "oops"})
    assert _values(bare_session, "task", task) == {}


@pytest.mark.parametrize(
    ("data_type", "rules", "stored", "tightened"),
    [
        ("number", {"max": 100}, 80, {"max": 50}),
        ("number", {"min": 0}, 3, {"min": 10}),
        ("text", {"max_length": 20}, "אורך שמונה-עשרה!", {"max_length": 5}),
        ("date", {}, "2024-01-01", {"min": "2025-01-01"}),
    ],
)
def test_defect_resaving_an_unchanged_value_after_rules_were_tightened(shared, data_type, rules, stored, tightened):
    """DEFECT: rules "never rewrite stored values", yet set_values re-validates a field even when the submitted value
    equals the stored one. A generated form re-submits every field, so after a rule is tightened no other field of
    the record can be saved any more (the archived-reference case is deliberately tolerated, rules are not)."""
    type_id = make_type(shared)
    field = make_field(shared, type_id, data_type, rules=rules)
    note = make_field(shared, type_id, "text")
    task = make_task(shared, type_id)
    wt.set_values(shared, "task", task, {field: stored})
    wt.update_field(shared, field, rules=tightened)
    wt.set_values(shared, "task", task, {field: stored, note: "הערה חדשה"})
    assert _values(shared, "task", task)[note] == "הערה חדשה"
    assert _values(shared, "task", task)[field] in (stored, float(stored) if data_type == "number" else stored)


@pytest.mark.parametrize(
    ("data_type", "tightened", "stored", "attempt"),
    [("number", {"max": 50}, 80, 90), ("text", {"max_length": 5}, "abcdefgh", "abcdefghi"),
     ("date", {"min": "2025-01-01"}, "2024-01-01", "2024-06-01")],
)  # fmt: skip
def test_a_changed_value_is_still_checked_against_the_tightened_rules(shared, data_type, tightened, stored, attempt):
    """Complement of the defect above (this part holds): a value that CHANGES must satisfy the new rule."""
    type_id = make_type(shared)
    field = make_field(shared, type_id, data_type)
    task = make_task(shared, type_id)
    wt.set_values(shared, "task", task, {field: stored})
    wt.update_field(shared, field, rules=tightened)
    with pytest.raises(ValidationError):
        wt.set_values(shared, "task", task, {field: attempt})
    # lowering is fine again
    ok = {"number": 10, "text": "abc", "date": "2026-01-01"}[data_type]
    wt.set_values(shared, "task", task, {field: ok})


# ===================================================================================== schema gaps (not fixable here)


def _raw_type_and_field(session, data_type="text", key="ab"):
    type_id = make_type(session)
    return type_id, store.insert(
        session, "field_definition",
        {"work_type_id": type_id, "key": key, "label": "שדה גולמי", "data_type": data_type, "position": 1},
        kind="field_definition",
    )  # fmt: skip


@pytest.mark.parametrize("key", ["ab C!", "ab c", "ab-c", "abא", "ab\n", "ab; DROP"])
def test_database_refuses_malformed_field_keys(shared, key):
    """The schema guarantees ^[a-z][a-z0-9_]*$ (a GLOB cannot repeat a class, so the check is "starts with a letter"
    AND "contains nothing outside the alphabet"). The service guards new keys, but the seed / template import
    write keys directly."""
    type_id = make_type(shared)
    with pytest.raises(sqlite3.IntegrityError):
        store.insert(
            shared, "field_definition",
            {"work_type_id": type_id, "key": key, "label": "שדה", "data_type": "text", "position": 1},
            kind="field_definition",
        )  # fmt: skip


def test_choices_cannot_be_deleted_by_raw_sql(shared):
    """The spec says choices are archived, never deleted: a trigger refuses the direct delete of an unreferenced
    choice too (the RESTRICT foreign keys of the values protect a used one)."""
    type_id = make_type(shared)
    _, ids = make_choice_field(shared, type_id)
    with pytest.raises(sqlite3.IntegrityError):
        shared.conn.execute("DELETE FROM field_choice WHERE id = ?", (ids[0],))


def test_choice_key_and_field_are_immutable_by_raw_sql(shared):
    """Choice defaults are stored as choice KEYS and values must stay with their own field, so a raw UPDATE of
    field_choice.key or field_id is refused (field_choice has the same immutability trigger as field_definition)."""
    type_id = make_type(shared)
    field, ids = make_choice_field(shared, type_id)
    other, _ = make_choice_field(shared, type_id)
    with pytest.raises(sqlite3.IntegrityError):
        shared.conn.execute("UPDATE field_choice SET key = 'zzz' WHERE id = ?", (ids[0],))
    with pytest.raises(sqlite3.IntegrityError):
        shared.conn.execute("UPDATE field_choice SET field_id = ? WHERE id = ?", (other, ids[0]))


# ================================================================================================ held up: input


@pytest.mark.parametrize(
    ("first", "second"),
    [("שָׁלוֹם", "שלום"), ("מחקר ארוך", "מחקר ארוכ"), ("ABC", "abc"), ("שלום", "שלוֹם")],
)
def test_names_and_labels_fold_niqqud_case_and_final_letters(shared, first, second):
    prefix = unique("")
    wt.create_work_type(shared, prefix + first)
    with refuses("duplicate_name"):
        wt.create_work_type(shared, prefix + second)
    type_id = make_type(shared)
    field = make_field(shared, type_id, "text", prefix + first)
    with refuses("duplicate_name"):
        make_field(shared, type_id, "text", prefix + second)
    other = make_field(shared, type_id, "choice")
    wt.add_choice(shared, other, prefix + first)
    with refuses("duplicate_name"):
        wt.add_choice(shared, other, prefix + second)
    assert wt.get_field(shared.conn, field).label == (prefix + first).strip()


@pytest.mark.parametrize(
    "label",
    ["'; DROP TABLE field_definition; --", "100% _wild_ [x] *?", "שדה 😀 עם אימוג'י", "\"; --", "a" * 200,
     "{0} {name} {{x}}", "שם‏ עם סימן RLM", "\\u0000 \\n"],
)  # fmt: skip
def test_hostile_labels_round_trip_and_do_not_break_messages(shared, label):
    type_id = make_type(shared)
    field = make_field(shared, type_id, "number", label, rules={"max": 1})
    task = make_task(shared, type_id)
    assert wt.describe_fields(shared.conn, type_id)[0].label == label.strip()
    assert shared.conn.execute("SELECT COUNT(*) FROM field_definition").fetchone()[0] > 0
    with pytest.raises(ValidationError) as info:
        wt.set_values(shared, "task", task, {field: 2})
    assert label.strip() in info.value.user_message()  # parameters are never re-parsed as templates
    wt.set_values(shared, "task", task, {field: 1})
    row = audit_rows(shared.conn, "task", task, "field_values_set")[-1]
    assert list(changes_of(row)) == [label.strip()]


@pytest.mark.parametrize("ref", ["f1'; DROP TABLE task_field_value; --", "{0}", "\ud83d", "f1 ", " f1", "F1", "1", ""])
def test_hostile_field_references_are_unknown_fields(shared, ref):
    type_id = make_type(shared)
    make_field(shared, type_id, "text")  # key f1
    task = make_task(shared, type_id)
    with pytest.raises(ValidationError) as info:
        wt.set_values(shared, "task", task, {ref: "x"})
    assert info.value.code == "fieldvalue_unknown_field"
    assert ref in info.value.user_message()  # shown (LTR-isolated), never interpreted as a template
    assert _values(shared, "task", task) == {}
    assert shared.conn.execute("SELECT COUNT(*) FROM task_field_value").fetchone()[0] >= 0


@pytest.mark.parametrize("key", ["ａｂ", "a٣", "ab\n", "ab ", " ab", "Ab", "a", "9a", "_a", "a-b", "אב", "a" * 41, ""])
def test_lookalike_and_malformed_field_keys_are_refused(shared, key):
    type_id = make_type(shared)
    with refuses("worktype_key_invalid"):
        make_field(shared, type_id, "text", key=key)


@pytest.mark.parametrize("key", ["ａ1", "a٣", "ab\n", "a b", " ab", "Ab", "a", "_a", "a-b", "אב", "a" * 41, ""])
def test_lookalike_and_malformed_choice_keys_are_refused(shared, key):
    field = make_field(shared, make_type(shared), "choice")
    with refuses("worktype_key_invalid"):
        wt.add_choice(shared, field, unique("אפשרות"), key=key)


@pytest.mark.parametrize("key", ["9a", "a_", "a__b", "ab", "a" * 40])
def test_boundary_keys_that_are_valid(shared, key):
    type_id = make_type(shared)
    field = make_field(shared, type_id, "text", key=key) if key[0].isalpha() else None
    if field is not None:
        assert wt.get_field(shared.conn, field).key == key
    choice_field = make_field(shared, type_id, "choice")
    choice = wt.add_choice(shared, choice_field, unique("אפשרות"), key=key)
    assert wt.get_field(shared.conn, choice_field).choice(choice).key == key


def test_update_functions_cannot_smuggle_columns(shared):
    type_id = make_type(shared)
    field = make_field(shared, type_id, "text")
    for column in ("archived_at", "is_builtin", "uid", "id", "default_workflow_id", "created_at", "name_norm"):
        with pytest.raises(ValueError):
            wt.update_work_type(shared, type_id, **{column: 1})
    for column in ("archived_at", "default_json", "rules_json", "uid", "id", "created_at"):
        with pytest.raises(ValueError):
            wt.update_field(shared, field, **{column: 1})
    row = wt.get_work_type(shared.conn, type_id)
    assert row["archived_at"] is None and row["default_workflow_id"] is None and not row["is_builtin"]


@pytest.mark.parametrize("raw", ["2024-02-29", date(2024, 2, 29), "9999-12-31", "0001-01-01", date.min, date.max])
def test_dates_at_the_calendar_edges_are_accepted(shared, raw):
    type_id = make_type(shared)
    field = make_field(shared, type_id, "date")
    task = make_task(shared, type_id)
    wt.set_values(shared, "task", task, {field: raw})
    stored = _values(shared, "task", task)[field]
    assert stored == (raw if isinstance(raw, str) else raw.isoformat())


@pytest.mark.parametrize(
    "raw",
    ["2023-02-29", "0000-01-01", "2024-13-01", "2024-00-10", "2024-1-1", "24-01-01", "2024/01/01", "20240101",
     "2024-W01-1", "2024-01-01T00:00", "２０２４-０１-０１", "1/1/2024", "2024-01-01 ", "٢٠٢٤-٠١-٠١"],
)  # fmt: skip
def test_malformed_dates_are_refused_with_nothing_written(shared, raw):
    type_id = make_type(shared)
    field = make_field(shared, type_id, "date")
    task = make_task(shared, type_id)
    if raw == "2024-01-01 ":  # surrounding whitespace is trimmed, like every other text input
        wt.set_values(shared, "task", task, {field: raw})
        return
    before = audit_count(shared.conn)
    with pytest.raises(ValidationError):
        wt.set_values(shared, "task", task, {field: raw})
    assert audit_count(shared.conn) == before and _values(shared, "task", task) == {}


@pytest.mark.parametrize(
    "raw", ["1e5", "0x10", "1_000", "١٢٣", "5.", ".5", "--5", "+-5", "1,5", "NaN", "inf", "-inf", "Infinity", "1 2",
            True, False, float("nan"), float("inf"), -float("inf"), [], {}, b"5", 10**400, "9" * 400],
)  # fmt: skip
def test_malformed_numbers_are_refused(shared, raw):
    type_id = make_type(shared)
    field = make_field(shared, type_id, "number")
    task = make_task(shared, type_id)
    with pytest.raises(ValidationError):
        wt.set_values(shared, "task", task, {field: raw})
    assert _values(shared, "task", task) == {}


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("0.1", 0.1), ("-0", 0.0), ("+5", 5.0), (" 7 ", 7.0), (3, 3.0), (-2.5, -2.5), ("007", 7.0), (1e300, 1e300),
     ("1" + "0" * 300, 1e300)],
)  # fmt: skip
def test_numbers_round_trip_as_floats(shared, raw, expected):
    type_id = make_type(shared)
    field = make_field(shared, type_id, "number")
    task = make_task(shared, type_id)
    wt.set_values(shared, "task", task, {field: raw})
    stored = _values(shared, "task", task)[field]
    assert stored == expected and isinstance(stored, float)


def test_text_limit_counts_code_points_exactly(shared):
    type_id = make_type(shared)
    field = make_field(shared, type_id, "text", rules={"max_length": 5})
    task = make_task(shared, type_id)
    wt.set_values(shared, "task", task, {field: "אבגדה"})
    with pytest.raises(ValidationError):
        wt.set_values(shared, "task", task, {field: "אבגדהו"})
    wt.set_values(shared, "task", task, {field: "😀😀😀😀😀"})  # 5 code points, 10 UTF-16 units
    assert _values(shared, "task", task)[field] == "😀😀😀😀😀"
    with pytest.raises(ValidationError):
        wt.set_values(shared, "task", task, {field: "😀😀😀😀😀😀"})


# ============================================================================================= held up: state


def test_archived_choice_lifecycle_against_stored_values(shared):
    type_id = make_type(shared)
    field, (a, b, c) = make_choice_field(shared, type_id)
    task = make_task(shared, type_id)
    other = make_task(shared, type_id)
    wt.set_values(shared, "task", task, {field: b})
    wt.archive_choice(shared, b)
    assert wt.set_values(shared, "task", task, {field: b}) == {}  # unchanged: allowed, a no-op
    with pytest.raises(ValidationError):
        wt.set_values(shared, "task", other, {field: b})  # new value: refused
    wt.set_values(shared, "task", task, {field: None})  # clearing is always allowed
    with pytest.raises(ValidationError):
        wt.set_values(shared, "task", task, {field: b})  # and the archived choice cannot come back
    wt.restore_choice(shared, b)
    wt.set_values(shared, "task", task, {field: "c2"})
    assert _values(shared, "task", task) == {field: b}


def test_archived_label_can_be_reused_but_the_old_choice_then_cannot_be_restored(shared):
    type_id = make_type(shared)
    field, (a, b, c) = make_choice_field(shared, type_id, ("אלף", "בית", "גימל"))
    wt.archive_choice(shared, a)
    reused = wt.add_choice(shared, field, "אלף")
    with refuses("duplicate_name"):
        wt.restore_choice(shared, a)
    assert [x.id for x in wt.list_choices(shared.conn, field)] == [b, c, reused]
    assert [x.archived for x in wt.list_choices(shared.conn, field, include_archived=True)] == [False] * 3 + [True]


def test_multichoice_with_an_archived_member(shared):
    type_id = make_type(shared)
    field, (a, b, c) = make_choice_field(shared, type_id, multi=True)
    task = make_task(shared, type_id)
    wt.set_values(shared, "task", task, {field: [a, b]})
    wt.archive_choice(shared, b)
    before = audit_count(shared.conn)
    assert wt.set_values(shared, "task", task, {field: [b, a]}) == {}  # same set, other order
    assert wt.set_values(shared, "task", task, {field: ["c1", "c2"]}) == {}
    assert audit_count(shared.conn) == before
    wt.set_values(shared, "task", task, {field: [a, c]})  # dropping the archived member and adding a live one
    assert _values(shared, "task", task)[field] == (a, c)
    with pytest.raises(ValidationError):
        wt.set_values(shared, "task", task, {field: [a, c, b]})  # re-adding the archived one is refused


def test_a_failed_set_is_atomic_even_when_the_bad_field_comes_last(shared):
    type_id = make_type(shared)
    text = make_field(shared, type_id, "text")
    number = make_field(shared, type_id, "number", rules={"max": 3})
    multi, (a, b, c) = make_choice_field(shared, type_id, multi=True)
    task = make_task(shared, type_id)
    wt.set_values(shared, "task", task, {text: "ישן", multi: [a]})
    snapshot, audits = _values(shared, "task", task), audit_count(shared.conn)
    with pytest.raises(ValidationError):
        wt.set_values(shared, "task", task, {text: "חדש", multi: [b, c], number: 99})
    assert _values(shared, "task", task) == snapshot and audit_count(shared.conn) == audits


def test_values_follow_the_record_type_and_come_back(shared):
    first, second = make_type(shared), make_type(shared)
    a = make_field(shared, first, "text", key="shared_key")
    b = make_field(shared, second, "text", key="shared_key")
    task = make_task(shared, first)
    wt.set_values(shared, "task", task, {"shared_key": "של א"})
    store.update(shared, "task", task, {"work_type_id": second}, kind="task")
    assert _values(shared, "task", task) == {}
    wt.set_values(shared, "task", task, {"shared_key": "של ב"})
    assert wt.get_values(shared.conn, "task", task, include_other_types=True) == {a: "של א", b: "של ב"}
    assert [s.id for s in wt.entity_fields(shared.conn, "task", task)] == [b]
    store.update(shared, "task", task, {"work_type_id": first}, kind="task")
    assert _values(shared, "task", task) == {a: "של א"}
    with pytest.raises(ValidationError):  # a field of the other type cannot be addressed by id either
        wt.set_values(shared, "task", task, {b: "x"})


def test_archived_type_keeps_serving_records_but_accepts_no_definition_changes(shared):
    type_id = make_type(shared, applies_project=True)
    field = make_field(shared, type_id, "text")
    project = make_project(shared, type_id)
    wt.set_values(shared, "project", project, {field: "לפני"})
    wt.archive_work_type(shared, type_id)
    wt.set_values(shared, "project", project, {field: "אחרי"})
    assert _values(shared, "project", project) == {field: "אחרי"}
    for call in (
        lambda: wt.create_field(shared, type_id, "חדש", "text"),
        lambda: wt.update_field(shared, field, label="שם אחר"),
        lambda: wt.archive_field(shared, field),
        lambda: wt.update_work_type(shared, type_id, name="שם אחר"),
        lambda: wt.set_default_workflow(shared, type_id, None),
    ):
        with refuses("worktype_archived_edit"):
            call()
    assert [s.id for s in wt.describe_fields(shared.conn, type_id)] == [field]


def test_apply_defaults_is_idempotent_and_never_overwrites(shared):
    type_id = make_type(shared)
    flag = make_field(shared, type_id, "bool", default=False)
    count = make_field(shared, type_id, "number", default=0)
    text = make_field(shared, type_id, "text", default="ברירת מחדל")
    multi, (a, b, c) = make_choice_field(shared, type_id, multi=True)
    wt.update_field(shared, multi, default=[a, c])
    task = make_task(shared, type_id)
    wt.set_values(shared, "task", task, {text: "שלי"})
    first = wt.apply_defaults(shared, "task", task)
    assert set(first) == {flag, count, multi}
    assert _values(shared, "task", task) == {flag: False, count: 0.0, text: "שלי", multi: (a, c)}
    audits = audit_count(shared.conn)
    assert wt.apply_defaults(shared, "task", task) == {}
    assert audit_count(shared.conn) == audits
    wt.set_values(shared, "task", task, {flag: True})
    assert wt.apply_defaults(shared, "task", task) == {} and _values(shared, "task", task)[flag] is True


def test_missing_required_edge_cases(shared):
    type_id = make_type(shared)
    must = make_field(shared, type_id, "bool", required=True)
    soft = make_field(shared, type_id, "text")
    multi, (a, b, c) = make_choice_field(shared, type_id, multi=True, required=True)
    task = make_task(shared, type_id)
    assert [s.id for s in wt.missing_required(shared.conn, "task", task)] == [must, multi]
    wt.set_values(shared, "task", task, {must: False, multi: [a]})
    assert wt.missing_required(shared.conn, "task", task) == []  # False is a value
    wt.set_values(shared, "task", task, {multi: []})
    assert [s.id for s in wt.missing_required(shared.conn, "task", task)] == [multi]
    assert [s.id for s in wt.missing_required(shared.conn, "task", task, iter([soft, soft, multi]))] == [soft, multi]
    assert wt.missing_required(shared.conn, "task", task, []) == []
    with pytest.raises(ValidationError) as info:
        wt.require_complete(shared.conn, "task", task)
    assert info.value.params["field_ids"] == (multi,)
    wt.archive_field(shared, multi)
    assert wt.missing_required(shared.conn, "task", task) == []  # archived fields are never demanded


def test_ordering_survives_archive_restore_reorder_cycles(shared):
    type_id = make_type(shared)
    f1, f2, f3, f4 = (make_field(shared, type_id, "text") for _ in range(4))
    wt.archive_field(shared, f2)
    wt.reorder_fields(shared, type_id, [f4, f1, f3])
    assert [s.id for s in wt.describe_fields(shared.conn, type_id)] == [f4, f1, f3]
    assert [s.id for s in wt.describe_fields(shared.conn, type_id, True)] == [f4, f1, f3, f2]
    with refuses("worktype_reorder_mismatch"):
        wt.reorder_fields(shared, type_id, [f4, f1, f3, f2])  # the archived one is not part of the live order
    wt.restore_field(shared, f2)
    assert [s.id for s in wt.describe_fields(shared.conn, type_id)] == [f4, f1, f3, f2]
    wt.reorder_fields(shared, type_id, [f2, f3, f1, f4])
    assert [s.id for s in wt.describe_fields(shared.conn, type_id)] == [f2, f3, f1, f4]
    assert [s.position for s in wt.describe_fields(shared.conn, type_id)] == [1, 2, 3, 4]


def test_duplicates_of_duplicates_get_distinct_names_and_independent_definitions(shared):
    source = make_type(shared, unique("מקור"))
    field, ids = make_choice_field(shared, source)
    wt.update_field(shared, field, default=ids[0])
    first = wt.duplicate_work_type(shared, source)
    second = wt.duplicate_work_type(shared, source)
    nested = wt.duplicate_work_type(shared, first)
    names = [wt.get_work_type(shared.conn, i)["name"] for i in (first, second, nested)]
    base = wt.get_work_type(shared.conn, source)["name"]
    assert names == [f"העתק של {base}", f"העתק של {base} (2)", f"העתק של העתק של {base}"]
    copy_field = wt.describe_fields(shared.conn, second)[0]
    assert copy_field.default == "c1" and copy_field.id != field and copy_field.uid != wt.get_field(shared.conn, field).uid
    assert {c.id for c in copy_field.choices}.isdisjoint(ids)
    wt.archive_choice(shared, copy_field.choices[0].id)
    assert wt.get_field(shared.conn, field).default == "c1"  # the original keeps its default
    assert wt.get_field(shared.conn, copy_field.id).default is None


# ====================================================================================== held up: read-only, fuzz


def test_every_public_function_taking_a_session_refuses_a_read_only_session(ro_session):
    covered = 0
    for name in wt.__all__:
        function = getattr(wt, name)
        if not inspect.isfunction(function):
            continue
        parameters = list(inspect.signature(function).parameters.values())
        if not parameters or parameters[0].name != "session":
            continue
        required = [p for p in parameters if p.default is inspect.Parameter.empty and p.kind == p.POSITIONAL_OR_KEYWORD]
        with pytest.raises(ReadOnlyWorkspace):
            function(ro_session, *([1] * (len(required) - 1)))
        covered += 1
    assert covered >= 19  # the 19 mutators of the public API at review time; new ones are covered automatically


def test_reads_in_a_read_only_session_leave_the_workspace_untouched(make_workspace, ws_dir):
    path = make_workspace(seed=None)
    writer = ws.open_workspace(path, read_only=False, actor="כותב")
    type_id = make_type(writer, applies_project=True)
    choice, ids = make_choice_field(writer, type_id)
    multi, mids = make_choice_field(writer, type_id, multi=True)
    text = make_field(writer, type_id, "text", required=True, default="x")
    task = make_task(writer, type_id)
    wt.set_values(writer, "task", task, {choice: ids[0], multi: mids[:2]})
    writer.close()

    def fingerprint():
        return hashlib.sha256(path.read_bytes()).hexdigest(), sorted(p.name for p in ws_dir.iterdir())

    before = fingerprint()
    reader = ws.open_workspace(path, read_only=True, actor="קורא")
    conn = reader.conn
    wt.list_work_types(conn, include_archived=True, applies_to="project")
    wt.get_work_type(conn, type_id)
    wt.usage_counts(conn, type_id)
    wt.describe_fields(conn, type_id, True)
    wt.get_field(conn, choice)
    wt.list_choices(conn, multi, include_archived=True)
    wt.entity_fields(conn, "task", task, True)
    wt.get_values(conn, "task", task, include_other_types=True)
    assert [s.id for s in wt.missing_required(conn, "task", task)] == [text]
    with pytest.raises(ValidationError):
        wt.require_complete(conn, "task", task)
    wt.default_values(conn, type_id)
    wt.normalize_rules("number", {"min": 1})
    reader.close()
    assert fingerprint() == before


def test_random_operation_sequences_keep_every_invariant(shared):
    """Seeded fuzz: random valid/invalid sets, archive/restore of choices and persons. After every call: a refusal
    changes nothing and audits nothing; a success stores exactly what it reports; an archived choice or person can
    only ever be *kept*, never newly introduced; stored rows always satisfy the field's rules."""
    rng = random.Random(20260101)
    type_id = make_type(shared, applies_project=True)
    text = make_field(shared, type_id, "text", rules={"max_length": 4})
    number = make_field(shared, type_id, "number", rules={"min": -5, "max": 5})
    flag = make_field(shared, type_id, "bool")
    day = make_field(shared, type_id, "date", rules={"min": "2020-01-01"})
    people = [make_person(shared) for _ in range(3)]
    person = make_field(shared, type_id, "person")
    single, singles = make_choice_field(shared, type_id, ("א", "ב", "ג", "ד"))
    multi, multis = make_choice_field(shared, type_id, ("א", "ב", "ג", "ד"), multi=True)
    entities = [("task", make_task(shared, type_id)), ("project", make_project(shared, type_id))]
    choice_ids = {single: singles, multi: multis}
    archived_people: set[int] = set()
    garbage = [None, "", " ", "abcdef", "abc", -6, 6, 0, 2.5, "x", True, [], 10**30, "2019-12-31", "2020-01-01",
               "2021-02-30", date(2024, 1, 1), 0.5, "٣"]  # fmt: skip

    def draw(field):
        pick = rng.random()
        if pick < 0.25:
            return rng.choice(garbage)
        if field == single:
            return rng.choice([*singles, "c1", "c3", None, "nope", 0, 10**9])
        if field == multi:
            return rng.sample([*multis, "c2", "c4"], rng.randint(0, 3))
        if field == person:
            return rng.choice([*people, None, 0, -1, 10**9])
        return {text: "abc", number: 3, flag: rng.random() < 0.5, day: "2024-05-05"}[field]

    for _ in range(400):
        kind, entity = rng.choice(entities)
        action = rng.random()
        if action < 0.12:
            field = rng.choice([single, multi])
            choice = rng.choice(choice_ids[field])
            live = {c.id for c in wt.list_choices(shared.conn, field)}
            (wt.archive_choice if choice in live else wt.restore_choice)(shared, choice)
            continue
        if action < 0.16:
            victim = rng.choice(people)
            if victim not in archived_people:
                store.update(shared, "person", victim, {"archived_at": store.now()}, kind="person")
                archived_people.add(victim)
            continue
        fields = rng.sample([text, number, flag, day, person, single, multi], rng.randint(1, 4))
        request = {f: draw(f) for f in fields}
        before, audits = _values(shared, kind, entity), audit_count(shared.conn)
        archived_choices = {c.id for f in choice_ids for c in wt.list_choices(shared.conn, f, include_archived=True) if c.archived}
        try:
            changes = wt.set_values(shared, kind, entity, request)
        except ValidationError as exc:
            assert exc.user_message()
            assert _values(shared, kind, entity) == before and audit_count(shared.conn) == audits
            continue
        after = _values(shared, kind, entity)
        assert audit_count(shared.conn) == audits + (1 if changes else 0)
        for field_id, (old, new) in changes.items():
            assert old == before.get(field_id) and after.get(field_id) == new
        assert {k: v for k, v in after.items() if k not in changes} == {k: v for k, v in before.items() if k not in changes}
        for field_id in choice_ids:
            new_ids = set(after.get(field_id, ())) if field_id == multi else {after[field_id]} if field_id in after else set()
            old_ids = set(before.get(field_id, ())) if field_id == multi else {before[field_id]} if field_id in before else set()
            assert not ((new_ids - old_ids) & archived_choices)
        if person in changes and changes[person][1] is not None:
            assert changes[person][1] not in archived_people or changes[person][1] == before.get(person)
        if text in after:
            assert 0 < len(after[text]) <= 4
        if number in after:
            assert -5 <= after[number] <= 5
        if day in after:
            assert after[day] >= "2020-01-01"
    tables = ("task_field_value", "project_field_value")
    for table in tables:  # the typed-column invariant held for every stored row
        column_count = "(v_text IS NOT NULL) + (v_num IS NOT NULL) + (v_date IS NOT NULL) + (v_bool IS NOT NULL)"
        column_count += " + (v_person_id IS NOT NULL) + (v_choice_id IS NOT NULL) + (v_resource_id IS NOT NULL)"
        assert shared.conn.execute("SELECT COUNT(*) FROM " + table + " WHERE " + column_count + " <> 1").fetchone()[0] == 0  # noqa: S608


def test_audit_values_are_json_and_long_text_is_cut(shared):
    type_id = make_type(shared)
    longtext = make_field(shared, type_id, "longtext")
    person_field = make_field(shared, type_id, "person")
    number = make_field(shared, type_id, "number")
    task = make_task(shared, type_id)
    person = make_person(shared, "אדם בעל שם")
    wt.set_values(shared, "task", task, {longtext: "ש" * 5000, person_field: person, number: 2.5}, reason="סיבה")
    row = audit_rows(shared.conn, "task", task, "field_values_set")[-1]
    payload = json.loads(row["changes_json"])
    assert len(payload) == 3 and row["reason"] == "סיבה"
    cut = next(v for v in payload.values() if isinstance(v[1], str) and v[1].startswith("ש"))
    assert len(cut[1]) == 201 and cut[1].endswith("…")
    assert any(v == [None, "אדם בעל שם"] for v in payload.values())
    stored = _values(shared, "task", task)[longtext]
    assert len(stored) == 5000  # only the audit copy is cut
