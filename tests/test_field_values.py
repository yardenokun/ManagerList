"""Typed custom-field values: strict validation per data type, storage, required fields, defaults, DB invariants."""

from __future__ import annotations

import sqlite3
from datetime import date, datetime

import pytest
from helpers_worktypes import (
    audit_count,
    audit_rows,
    changes_of,
    count_rows,
    make_choice_field,
    make_entity,
    make_field,
    make_person,
    make_project,
    make_task,
    make_type,
    refuses,
)

from researchmanager.core import workspace as ws
from researchmanager.core import worktypes as wt
from researchmanager.core.constants import FIELD_TYPES


@pytest.fixture(scope="module")
def shared(tmp_path_factory):
    """One writable, unseeded workspace for the whole module: every test works on its own work type and records
    (unique names, per-record counts), which keeps ~500 cases fast without sharing any state between them."""
    path = tmp_path_factory.mktemp("field_values") / "values.rmdb"
    ws.create_workspace(path, "ערכי שדות", actor="tester", seed=None)
    session = ws.open_workspace(path, read_only=False, actor="בודק")
    yield session
    session.close()


def _count(conn, table: str, fk: str, entity: int) -> int:
    return conn.execute("SELECT COUNT(*) FROM " + table + " WHERE " + fk + " = ?", (entity,)).fetchone()[0]  # noqa: S608


class Env:
    """One work type with one record of the parametrized kind ("task" / "project")."""

    def __init__(self, session, kind: str) -> None:
        self.session, self.kind = session, kind
        self.type_id = make_type(session, applies_project=True)
        self.entity = make_entity(session, kind, self.type_id)
        self.table = kind + "_field_value"
        self.choice_table = kind + "_field_choice"
        self.fk = kind + "_id"

    def field(self, data_type: str, label: str | None = None, **kwargs) -> int:
        return make_field(self.session, self.type_id, data_type, label, **kwargs)

    def choice_field(self, labels=("אלף", "בית", "גימל"), *, multi: bool = False, **kwargs):
        return make_choice_field(self.session, self.type_id, labels, multi=multi, **kwargs)

    def set(self, values, entity: int | None = None):
        return wt.set_values(self.session, self.kind, entity or self.entity, values)

    def get(self, entity: int | None = None, **kwargs):
        return wt.get_values(self.session.conn, self.kind, entity or self.entity, **kwargs)

    def other_entity(self, work_type_id: int | None = None) -> int:
        return make_entity(self.session, self.kind, self.type_id if work_type_id is None else work_type_id)

    def rows(self, entity: int | None = None) -> int:
        """Rows in the single-value table of ``entity`` (default: the Env's own record)."""
        return _count(self.session.conn, self.table, self.fk, entity or self.entity)

    def choice_rows(self, entity: int | None = None) -> int:
        return _count(self.session.conn, self.choice_table, self.fk, entity or self.entity)

    def raw(self, field_id: int, entity: int | None = None):
        return self.session.conn.execute(
            "SELECT * FROM " + self.table + " WHERE " + self.fk + " = ? AND field_id = ?",  # noqa: S608
            (entity or self.entity, field_id),
        ).fetchone()


@pytest.fixture(params=["task", "project"])
def env(request, shared) -> Env:
    return Env(shared, request.param)


# ============================================================================================ text


@pytest.mark.parametrize(
    ("data_type", "raw", "expected"),
    [
        ("text", "  שלום עולם  ", "שלום עולם"),
        ("text", "a" * 1000, "a" * 1000),
        ("longtext", "שורה 1\nשורה 2\n\nשורה 4  ", "שורה 1\nשורה 2\n\nשורה 4"),
        ("longtext", "ת" * 50_000, "ת" * 50_000),
        ("text", "שלום\tעולם", "שלום\tעולם"),
    ],
    ids=["trimmed", "limit-text", "multiline", "limit-longtext", "tab"],
)
def test_text_values_are_trimmed_and_stored(env, data_type, raw, expected):
    fid = env.field(data_type)
    assert env.set({fid: raw}) == {fid: (None, expected)}
    assert env.get() == {fid: expected}
    row = env.raw(fid)
    assert row["v_text"] == expected and row["v_num"] is None and row["v_choice_id"] is None


@pytest.mark.parametrize("data_type", ["text", "longtext"])
@pytest.mark.parametrize("raw", [5, 1.5, True, False, b"abc", ["a"], {"a": 1}, ("a",)])
def test_text_refuses_other_types(env, data_type, raw):
    fid = env.field(data_type)
    with refuses("fieldvalue_type"):
        env.set({fid: raw})
    assert env.rows() == 0


@pytest.mark.parametrize("data_type", ["text", "longtext"])
def test_text_refuses_nul(env, data_type):
    fid = env.field(data_type)
    with refuses("fieldvalue_type"):
        env.set({fid: "ab\x00cd"})


@pytest.mark.parametrize(
    ("data_type", "limit", "ok_length", "bad_length"),
    [("text", 1000, 1000, 1001), ("longtext", 50_000, 50_000, 50_001)],
)
def test_hard_length_limits(env, data_type, limit, ok_length, bad_length):
    fid = env.field(data_type)
    env.set({fid: "x" * ok_length})
    with refuses("fieldvalue_too_long") as info:
        env.set({fid: "x" * bad_length})
    assert str(limit) in info.value.user_message()
    assert env.get() == {fid: "x" * ok_length}


@pytest.mark.parametrize(
    ("raw", "ok"), [("abcde", True), ("  abcde  ", True), ("abcdef", False), ("א" * 5, True), ("א" * 6, False)]
)
def test_max_length_rule_boundary(env, raw, ok):
    fid = env.field("text", rules={"max_length": 5})
    if ok:
        env.set({fid: raw})
        assert env.get() == {fid: raw.strip()}
    else:
        with refuses("fieldvalue_too_long") as info:
            env.set({fid: raw})
        assert "5" in info.value.user_message()


def test_blank_text_clears_the_value(env):
    fid = env.field("text")
    env.set({fid: "משהו"})
    assert env.rows() == 1
    for blank in ("", "   ", "\n\t "):
        env.set({fid: "ערך"})
        assert env.set({fid: blank}) == {fid: ("ערך", None)}
        assert env.rows() == 0
    assert env.set({fid: ""}) == {}  # clearing what is not there changes nothing


# ============================================================================================ number


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (5, 5.0), (5.5, 5.5), ("5.5", 5.5), (" 7 ", 7.0), ("-3", -3.0), ("+4", 4.0), (0, 0.0), (-0.0, 0.0),
        (10**15, 1e15), (1e10, 1e10), ("0.000001", 1e-6), ("007", 7.0),
    ],
)  # fmt: skip
def test_number_accepts_numbers_and_plain_decimal_strings(env, raw, expected):
    fid = env.field("number")
    env.set({fid: raw})
    value = env.get()[fid]
    assert value == expected and isinstance(value, float)
    assert env.raw(fid)["v_num"] == expected


@pytest.mark.parametrize(
    "raw",
    [True, False, "abc", "1e3", "1,5", "5.", ".5", "--1", "1 2", "inf", "nan", "٣", "5%", float("nan"), float("inf"),
     float("-inf"), 10**400, [1], (1,), {"a": 1}, b"1"],
)  # fmt: skip
def test_number_refuses_everything_else(env, raw):
    fid = env.field("number")
    with refuses("fieldvalue_type"):
        env.set({fid: raw})
    assert env.rows() == 0


@pytest.mark.parametrize(
    ("raw", "outcome"),
    [
        (0, None), (10, None), (5, None), (0.0001, None), (9.9999, None), ("0", None), ("10", None),
        (-0.0001, "fieldvalue_too_small"), (10.0001, "fieldvalue_too_large"), (-1, "fieldvalue_too_small"),
        (11, "fieldvalue_too_large"), ("-1", "fieldvalue_too_small"), ("10.5", "fieldvalue_too_large"),
    ],
)  # fmt: skip
def test_number_min_max_boundaries_are_inclusive(env, raw, outcome):
    fid = env.field("number", rules={"min": 0, "max": 10})
    if outcome is None:
        env.set({fid: raw})
        assert env.get() == {fid: float(raw)}
    else:
        with refuses(outcome) as info:
            env.set({fid: raw})
        assert ("0" if outcome == "fieldvalue_too_small" else "10") in info.value.user_message()
        assert env.rows() == 0


def test_number_one_sided_and_fractional_limits(env):
    low = env.field("number", rules={"min": 0.5})
    high = env.field("number", rules={"max": -2})
    env.set({low: 0.5, high: -2})
    with refuses("fieldvalue_too_small") as info:
        env.set({low: 0.49})
    assert "0.5" in info.value.user_message()
    with refuses("fieldvalue_too_large") as info:
        env.set({high: -1.99})
    assert "-2" in info.value.user_message()
    env.set({low: 1e9, high: -1e9})  # the other side is unbounded


def test_number_update_changes_the_row_in_place(env):
    fid = env.field("number")
    env.set({fid: 1})
    assert env.set({fid: 2}) == {fid: (1.0, 2.0)}
    assert env.rows() == 1 and env.raw(fid)["v_num"] == 2.0
    assert env.set({fid: "2.0"}) == {}  # the same number in another spelling is no change


# ============================================================================================ date


def test_date_accepts_iso_strings_and_date_objects(env):
    first, second = env.field("date"), env.field("date")
    env.set({first: "2026-03-07", second: date(2024, 2, 29)})
    assert env.get() == {first: "2026-03-07", second: "2024-02-29"}
    env.set({first: " 2026-12-31 "})
    assert env.get()[first] == "2026-12-31"
    assert env.raw(first)["v_date"] == "2026-12-31"


@pytest.mark.parametrize(
    "raw",
    ["2026-02-30", "2025-02-29", "31/12/2026", "2026-1-1", "20260101", "2026-W01-1", "2026-01-01T00:00:00",
     "2026-13-01", "2026-00-10", "٢٠٢٦-٠١-٠١", "yesterday", "2026/01/01"],
)  # fmt: skip
def test_date_refuses_malformed_strings(env, raw):
    fid = env.field("date")
    with refuses("bad_date"):
        env.set({fid: raw})
    assert env.rows() == 0


@pytest.mark.parametrize("raw", [20260101, 1.5, True, b"2026-01-01", ["2026-01-01"], datetime(2026, 1, 1, 10, 30)])
def test_date_refuses_other_types_and_datetimes(env, raw):
    fid = env.field("date")
    with refuses("fieldvalue_type"):
        env.set({fid: raw})


@pytest.mark.parametrize(
    ("raw", "outcome"),
    [
        ("2026-01-01", None), ("2026-12-31", None), ("2026-06-15", None),
        ("2025-12-31", "fieldvalue_too_small"), ("2027-01-01", "fieldvalue_too_large"),
    ],
)  # fmt: skip
def test_date_min_max_boundaries_are_inclusive(env, raw, outcome):
    fid = env.field("date", rules={"min": "2026-01-01", "max": "2026-12-31"})
    if outcome is None:
        env.set({fid: raw})
        assert env.get() == {fid: raw}
    else:
        with refuses(outcome) as info:
            env.set({fid: raw})
        expected = "01/01/2026" if outcome == "fieldvalue_too_small" else "31/12/2026"
        assert expected in info.value.user_message()  # dd/MM/yyyy, never ISO


def test_blank_date_clears(env):
    fid = env.field("date")
    env.set({fid: "2026-01-01"})
    env.set({fid: ""})
    assert env.rows() == 0 and env.get() == {}


# ============================================================================================ bool


def test_bool_false_is_a_stored_value_not_an_absence(env):
    fid = env.field("bool")
    assert env.set({fid: False}) == {fid: (None, False)}
    assert env.rows() == 1 and env.raw(fid)["v_bool"] == 0
    value = env.get()[fid]
    assert value is False
    assert env.set({fid: True}) == {fid: (False, True)}
    assert env.get()[fid] is True and env.raw(fid)["v_bool"] == 1
    env.set({fid: None})
    assert env.rows() == 0


@pytest.mark.parametrize("raw", [0, 1, 2, "true", "false", "כן", "לא", [], 1.0, b"1", "0"])
def test_bool_refuses_everything_that_is_not_a_bool(env, raw):
    fid = env.field("bool")
    with refuses("fieldvalue_type"):
        env.set({fid: raw})
    assert env.rows() == 0


# ============================================================================================ choice


def test_choice_by_id_and_by_key(env):
    fid, ids = env.choice_field()
    assert env.set({fid: ids[1]}) == {fid: (None, ids[1])}
    assert env.get() == {fid: ids[1]} and env.raw(fid)["v_choice_id"] == ids[1]
    assert env.set({fid: "c3"}) == {fid: (ids[1], ids[2])}
    assert env.set({fid: " c3 "}) == {}  # keys are trimmed; the same choice is no change
    assert env.get() == {fid: ids[2]}
    assert env.rows() == 1


def test_choice_clear(env):
    fid, ids = env.choice_field()
    env.set({fid: ids[0]})
    assert env.set({fid: None}) == {fid: (ids[0], None)}
    assert env.rows() == 0


def test_choice_refusals(env):
    fid, ids = env.choice_field()
    other, other_ids = env.choice_field(["אחר"])
    for bad in (99999, 0, -1, "zz", "C1", "אלף"):
        with refuses("fieldvalue_choice_unknown"):
            env.set({fid: bad})
    with refuses("fieldvalue_choice_unknown"):
        env.set({fid: other_ids[0]})  # another field's choice id
    for bad in (True, 1.5, [ids[0]], b"c1", {"a": 1}):
        with refuses("fieldvalue_type"):
            env.set({fid: bad})
    assert env.rows() == 0


def test_archived_choice_is_not_offered_for_new_values_but_may_stay(env):
    fid, ids = env.choice_field()
    env.set({fid: ids[0]})
    wt.archive_choice(env.session, ids[0])
    assert env.set({fid: ids[0]}) == {}  # saving the form again with the unchanged archived value works
    assert env.get() == {fid: ids[0]}
    assert env.set({fid: "c1"}) == {}  # by key as well
    other_entity = env.other_entity()
    with refuses("archived_ref"):
        env.set({fid: ids[0]}, other_entity)  # a NEW value may not be archived
    with refuses("archived_ref"):
        env.set({fid: "c1"}, other_entity)
    env.set({fid: ids[1]})  # move to a live choice
    with refuses("archived_ref"):
        env.set({fid: ids[0]})  # and there is no way back to the archived one
    wt.restore_choice(env.session, ids[0])
    env.set({fid: ids[0]})
    assert env.get() == {fid: ids[0]}


def test_archived_choice_label_survives_for_history(env):
    fid, ids = env.choice_field(["שנשאר", "שיוסתר"])
    env.set({fid: ids[1]})
    wt.archive_choice(env.session, ids[1])
    stored = env.get()[fid]
    assert wt.get_field(env.session.conn, fid).choice(stored).label == "שיוסתר"
    assert [c.label for c in wt.describe_fields(env.session.conn, env.type_id)[0].choices] == ["שנשאר"]


# ============================================================================================ multichoice


def test_multichoice_stores_one_row_per_choice_in_the_choice_table(env):
    fid, ids = env.choice_field(["א", "ב", "ג", "ד"], multi=True)
    assert env.set({fid: [ids[2], "c1", ids[2]]}) == {fid: (None, (ids[0], ids[2]))}  # ids and keys; deduplicated
    assert env.get() == {fid: (ids[0], ids[2])}
    assert env.rows() == 0 and env.choice_rows() == 2  # never in the single-value table


@pytest.mark.parametrize("container", [list, tuple, set, frozenset])
def test_multichoice_accepts_any_collection(env, container):
    fid, ids = env.choice_field(multi=True)
    env.set({fid: container([ids[1], ids[0]])})
    assert env.get() == {fid: (ids[0], ids[1])}  # always in the choices' own order


def test_multichoice_add_and_remove_changes_only_the_difference(env):
    fid, ids = env.choice_field(["א", "ב", "ג", "ד"], multi=True)
    env.set({fid: [ids[0], ids[1]]})
    assert env.set({fid: [ids[1], ids[2]]}) == {fid: ((ids[0], ids[1]), (ids[1], ids[2]))}
    assert env.get() == {fid: (ids[1], ids[2])} and env.choice_rows() == 2
    assert env.set({fid: [ids[2], ids[1]]}) == {}  # same set, other order: no change
    env.set({fid: [*ids]})
    assert env.choice_rows() == 4
    assert env.set({fid: []}) == {fid: (tuple(ids), None)}
    assert env.get() == {} and env.choice_rows() == 0
    env.set({fid: [ids[0]]})
    env.set({fid: None})
    assert env.choice_rows() == 0


def test_multichoice_is_per_record_and_per_field(env):
    fid, ids = env.choice_field(multi=True)
    other_field, other_ids = env.choice_field(["ש"], multi=True)
    second = env.other_entity()
    env.set({fid: [ids[0]], other_field: [other_ids[0]]})
    env.set({fid: [ids[1], ids[2]]}, second)
    assert env.get() == {fid: (ids[0],), other_field: (other_ids[0],)}
    assert env.get(second) == {fid: (ids[1], ids[2])}


@pytest.mark.parametrize(
    ("build", "code"),
    [
        (lambda ids, other: "c1", "fieldvalue_type"),
        (lambda ids, other: 5, "fieldvalue_type"),
        (lambda ids, other: {"c1": 1}, "fieldvalue_type"),
        (lambda ids, other: [ids[0], 99999], "fieldvalue_choice_unknown"),
        (lambda ids, other: [ids[0], "zz"], "fieldvalue_choice_unknown"),
        (lambda ids, other: [ids[0], other[0]], "fieldvalue_choice_unknown"),
        (lambda ids, other: [ids[0], True], "fieldvalue_type"),
        (lambda ids, other: [ids[0], 1.5], "fieldvalue_type"),
        (lambda ids, other: [[ids[0]]], "fieldvalue_type"),
    ],
    ids=["string", "int", "dict", "unknown-id", "unknown-key", "foreign", "bool", "float", "nested"],
)
def test_multichoice_refusals_write_nothing(env, build, code):
    fid, ids = env.choice_field(multi=True)
    _, other = env.choice_field(["ש"], multi=True)
    env.set({fid: [ids[2]]})
    with refuses(code):
        env.set({fid: build(ids, other)})
    assert env.get() == {fid: (ids[2],)}  # untouched
    assert env.choice_rows() == 1


def test_multichoice_archived_choices_may_stay_but_not_be_added(env):
    fid, ids = env.choice_field(multi=True)
    env.set({fid: [ids[0], ids[1]]})
    wt.archive_choice(env.session, ids[0])
    assert env.set({fid: [ids[0], ids[1]]}) == {}  # re-saving keeps the archived one
    env.set({fid: [ids[0], ids[1], ids[2]]})  # a live one is added next to it
    with refuses("archived_ref"):
        env.set({fid: [ids[0]]}, env.other_entity())  # a new record may not take it
    env.set({fid: [ids[1], ids[2]]})  # removing the archived one is always fine
    with refuses("archived_ref"):
        env.set({fid: [ids[0], ids[1], ids[2]]})  # and it cannot be re-added
    assert env.get() == {fid: (ids[1], ids[2])}


# ============================================================================================ person


def test_person_value(env):
    fid = env.field("person")
    anna, ben = make_person(env.session, "אנה"), make_person(env.session, "בן")
    assert env.set({fid: anna}) == {fid: (None, anna)}
    assert env.get() == {fid: anna} and env.raw(fid)["v_person_id"] == anna
    assert env.set({fid: ben}) == {fid: (anna, ben)}
    env.set({fid: None})
    assert env.rows() == 0


def test_person_must_exist_and_be_a_real_id(env):
    fid = env.field("person")
    with refuses("entity_not_found"):
        env.set({fid: 99999})
    for bad in (0, -1, True, 1.5, "5", b"5", [1]):
        with refuses("fieldvalue_type"):
            env.set({fid: bad})
    assert env.rows() == 0


def test_archived_person_cannot_be_chosen_but_may_stay(env):
    fid = env.field("person")
    gone = make_person(env.session, archived=True)
    with refuses("archived_ref"):
        env.set({fid: gone})
    leaver = make_person(env.session, "עוזב")
    env.set({fid: leaver})
    env.session.conn.execute("UPDATE person SET archived_at = '2026-01-01T00:00:00Z' WHERE id = ?", (leaver,))
    assert env.set({fid: leaver}) == {}  # the unchanged reference stays
    assert env.get() == {fid: leaver}
    with refuses("archived_ref"):
        env.set({fid: leaver}, env.other_entity())
    env.set({fid: make_person(env.session)})
    with refuses("archived_ref"):
        env.set({fid: leaver})  # no way back


# ============================================================================================ resource


@pytest.mark.parametrize("value", [1, 7, 123456, 10**9])
def test_resource_is_validated_as_a_positive_integer_only(env, value):
    fid = env.field("resource")
    assert env.set({fid: value}) == {fid: (None, value)}  # the resource table arrives in phase 3: no lookup yet
    assert env.get() == {fid: value} and env.raw(fid)["v_resource_id"] == value


@pytest.mark.parametrize("bad", [0, -1, True, 1.5, "5", b"5", [1], "abc"])
def test_resource_refuses_other_values(env, bad):
    fid = env.field("resource")
    with refuses("fieldvalue_type"):
        env.set({fid: bad})
    assert env.rows() == 0


def test_resource_clear(env):
    fid = env.field("resource")
    env.set({fid: 5})
    env.set({fid: None})
    assert env.rows() == 0


# ============================================================================================ set / get generics


def test_every_data_type_round_trips_with_python_types(env):
    person = make_person(env.session)
    single, single_ids = env.choice_field(["א", "ב"])
    multi, multi_ids = env.choice_field(["ג", "ד"], multi=True)
    fields = {t_: env.field(t_) for t_ in FIELD_TYPES if t_ not in ("choice", "multichoice")}
    values = {
        fields["text"]: "קצר", fields["longtext"]: "ארוך\nמאוד", fields["number"]: 2.5, fields["date"]: "2026-05-01",
        fields["bool"]: False, fields["person"]: person, fields["resource"]: 9, single: single_ids[1],
        multi: [multi_ids[1], multi_ids[0]],
    }  # fmt: skip
    env.set(values)
    got = env.get()
    assert got == {
        fields["text"]: "קצר", fields["longtext"]: "ארוך\nמאוד", fields["number"]: 2.5, fields["date"]: "2026-05-01",
        fields["bool"]: False, fields["person"]: person, fields["resource"]: 9, single: single_ids[1],
        multi: tuple(multi_ids),
    }  # fmt: skip
    assert env.rows() == 8 and env.choice_rows() == 2
    assert env.set(got) == {}  # feeding get_values straight back into set_values changes nothing


def test_values_can_be_keyed_by_field_key_or_id(env):
    a, b, c = env.field("text"), env.field("number"), env.field("text", "Sample ID")
    assert env.set({"f1": "x", b: 3, "sample_id": "y"}) == {a: (None, "x"), b: (None, 3.0), c: (None, "y")}
    assert env.get() == {a: "x", b: 3.0, c: "y"}


def test_one_field_cannot_be_given_twice(env):
    fid = env.field("text")
    with refuses("fieldvalue_duplicate"):
        env.set({"f1": "x", fid: "y"})
    assert env.rows() == 0


def test_unknown_fields_are_refused(env):
    env.field("text")
    for ref in ("nope", "F1", "f9", 99999):
        with refuses("fieldvalue_unknown_field") as info:
            env.set({ref: "x"})
        assert str(ref) in info.value.user_message()
    for ref in (None, 1.5, True, b"f1", ("f1",)):
        with refuses("invalid_value"):
            env.set({ref: "x"})


def test_a_field_of_another_type_is_not_applicable(env):
    other_type = make_type(env.session)
    foreign = make_field(env.session, other_type, "text", "שדה של סוג אחר")
    with refuses("fieldvalue_not_applicable") as info:
        env.set({foreign: "x"})
    assert "שדה של סוג אחר" in info.value.user_message()
    untyped = make_entity(env.session, env.kind, None)
    with refuses("fieldvalue_not_applicable"):
        env.set({foreign: "x"}, untyped)
    with refuses("fieldvalue_unknown_field"):
        env.set({"f1": "x"}, untyped)


def test_entity_and_kind_validation(env):
    fid = env.field("text")
    with refuses("entity_not_found"):
        env.set({fid: "x"}, 99999)
    for kind in ("step", "", None, "Task", 5):
        with refuses("invalid_value"):
            wt.set_values(env.session, kind, env.entity, {fid: "x"})
        with refuses("invalid_value"):
            wt.get_values(env.session.conn, kind, env.entity)
    with pytest.raises(TypeError):
        wt.set_values(env.session, env.kind, env.entity, [("f1", "x")])
    with refuses("entity_not_found"):
        wt.get_values(env.session.conn, env.kind, 99999)


def test_empty_values_change_nothing(env):
    env.field("text")
    before = audit_count(env.session.conn)
    assert env.set({}) == {}
    assert audit_count(env.session.conn) == before


def test_only_real_changes_are_written_and_audited(env):
    a, b = env.field("text"), env.field("number")
    env.set({a: "x", b: 1})
    before = audit_count(env.session.conn)
    assert env.set({a: "x", b: 1}) == {}
    assert audit_count(env.session.conn) == before
    assert env.set({a: "x", b: 2}) == {b: (1.0, 2.0)}
    assert audit_count(env.session.conn) == before + 1


def test_clearing_removes_the_row_and_get_values_omits_the_field(env):
    a, b = env.field("text"), env.field("bool")
    env.set({a: "x", b: True})
    assert env.set({a: None}) == {a: ("x", None)}
    assert env.get() == {b: True} and env.rows() == 1
    assert env.set({b: None}) == {b: (True, None)}
    assert env.get() == {} and env.rows() == 0


def test_records_do_not_share_values(env):
    fid = env.field("text")
    second = env.other_entity()
    env.set({fid: "ראשון"})
    env.set({fid: "שני"}, second)
    assert env.get() == {fid: "ראשון"} and env.get(second) == {fid: "שני"}


def test_tasks_and_projects_use_separate_tables(session):
    wid = make_type(session, applies_project=True)
    fid = make_field(session, wid, "text")
    task, project = make_task(session, wid), make_project(session, wid)
    wt.set_values(session, "task", task, {fid: "של משימה"})
    wt.set_values(session, "project", project, {fid: "של פרויקט"})
    assert wt.get_values(session.conn, "task", task) == {fid: "של משימה"}
    assert wt.get_values(session.conn, "project", project) == {fid: "של פרויקט"}
    assert count_rows(session.conn, "task_field_value") == 1 and count_rows(session.conn, "project_field_value") == 1


def test_archived_records_are_not_editable(env):
    fid = env.field("text")
    archived = make_entity(env.session, env.kind, env.type_id, archived=True)
    with refuses("worktype_archived_edit"):
        env.set({fid: "x"}, archived)
    with refuses("worktype_archived_edit"):
        env.set({}, archived)  # even the empty call tells you why
    env.session.conn.execute("UPDATE " + env.kind + " SET archived_at = NULL WHERE id = ?", (archived,))  # noqa: S608
    env.set({fid: "x"}, archived)


def test_archived_fields_cannot_be_set_but_stay_readable(env):
    live, dead = env.field("text", "חי"), env.field("text", "מת")
    env.set({live: "א", dead: "ב"})
    wt.archive_field(env.session, dead)
    with refuses("worktype_archived_edit"):
        env.set({dead: "ג"})
    with refuses("worktype_archived_edit"):
        env.set({"f2": None})
    assert env.get() == {live: "א", dead: "ב"}  # history stays visible
    assert env.set({live: "ד"}) == {live: ("א", "ד")}
    wt.restore_field(env.session, dead)
    env.set({dead: "ה"})


# ============================================================================================ other types and orphans


def test_values_of_a_type_the_record_no_longer_has_stay_but_are_hidden(env):
    fid = env.field("text", "של סוג א")
    env.set({fid: "נשמר"})
    other = make_type(env.session)
    other_field = make_field(env.session, other, "text", "של סוג ב")
    env.session.conn.execute("UPDATE " + env.kind + " SET work_type_id = ? WHERE id = ?", (other, env.entity))  # noqa: S608
    assert env.get() == {}  # hidden ...
    assert env.get(include_other_types=True) == {fid: "נשמר"}  # ... but still stored
    assert env.rows() == 1
    with refuses("fieldvalue_not_applicable"):
        env.set({fid: "x"})  # the old type's field cannot be edited any more
    env.set({"f1": "של סוג ב"})  # a key resolves against the CURRENT type
    assert env.get() == {other_field: "של סוג ב"}
    assert env.get(include_other_types=True) == {fid: "נשמר", other_field: "של סוג ב"}
    env.session.conn.execute("UPDATE " + env.kind + " SET work_type_id = ? WHERE id = ?", (env.type_id, env.entity))  # noqa: S608
    assert env.get() == {fid: "נשמר"}  # and they come back with the type


def test_records_without_a_type_have_no_visible_values(env):
    fid = env.field("text")
    env.set({fid: "x"})
    env.session.conn.execute("UPDATE " + env.kind + " SET work_type_id = NULL WHERE id = ?", (env.entity,))  # noqa: S608
    assert env.get() == {} and env.get(include_other_types=True) == {fid: "x"}


# ============================================================================================ atomicity


def test_validation_failure_writes_nothing_at_all(env):
    good, other_good = env.field("text"), env.field("number")
    bad = env.field("number", rules={"max": 1})
    before = audit_count(env.session.conn)
    with refuses("fieldvalue_too_large"):
        env.set({good: "x", other_good: 5, bad: 2})
    assert env.rows() == 0 and audit_count(env.session.conn) == before
    with refuses("fieldvalue_unknown_field"):
        env.set({good: "x", "nope": 1})
    assert env.rows() == 0


def test_a_failure_while_writing_rolls_everything_back(env, monkeypatch):
    a, b = env.field("text"), env.field("text")
    multi, ids = env.choice_field(multi=True)
    env.set({a: "קודם"})
    original = wt._write_value
    calls = {"n": 0}

    def flaky(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 3:
            raise RuntimeError("forced failure")
        return original(*args, **kwargs)

    monkeypatch.setattr(wt, "_write_value", flaky)
    before = audit_count(env.session.conn)
    with pytest.raises(RuntimeError, match="forced failure"):
        env.set({a: "חדש", b: "שני", multi: [ids[0]]})
    assert calls["n"] == 3
    monkeypatch.undo()
    assert env.get() == {a: "קודם"} and env.choice_rows() == 0
    assert audit_count(env.session.conn) == before and not env.session.conn.in_transaction
    env.set({a: "חדש", b: "שני", multi: [ids[0]]})  # the session still works
    assert env.get() == {a: "חדש", b: "שני", multi: (ids[0],)}


def test_a_failing_audit_write_rolls_the_values_back(env, monkeypatch):
    fid = env.field("text")

    def record(*args, **kwargs):
        raise RuntimeError("forced failure")

    monkeypatch.setattr(env.session, "record", record)
    with pytest.raises(RuntimeError, match="forced failure"):
        env.set({fid: "x"})
    monkeypatch.undo()
    assert env.rows() == 0


def test_set_values_joins_an_outer_transaction_and_rolls_back_with_it(env):
    from researchmanager.database.connection import tx

    fid = env.field("text")
    with pytest.raises(RuntimeError, match="outer"), tx(env.session.conn):
        env.set({fid: "x"})
        raise RuntimeError("outer failure")
    assert env.rows() == 0


# ============================================================================================ audit


def test_one_readable_audit_row_per_call(env):
    person = make_person(env.session, "דנה לוי")
    text = env.field("text", "הערה")
    single, ids = env.choice_field(["גבוה", "נמוך"], label="רמה")
    multi, mids = env.choice_field(["אדום", "כחול"], multi=True, label="צבעים")
    pers = env.field("person", "אחראי")
    num = env.field("number", "כמות")
    flag = env.field("bool", "אושר")
    when = env.field("date", "מועד")
    env.set({text: "א" * 300, single: ids[0], multi: mids, pers: person, num: 4, flag: False, when: "2026-05-01"})
    rows = audit_rows(env.session.conn, env.kind, env.entity)
    value_rows = [r for r in rows if r["operation"] == "field_values_set"]
    assert len(value_rows) == 1  # one row for the whole call
    changes = changes_of(value_rows[0])
    assert set(changes) == {"הערה", "רמה", "צבעים", "אחראי", "כמות", "אושר", "מועד"}
    assert changes["הערה"][0] is None and changes["הערה"][1] == "א" * 200 + "…"  # long text is cut in the log
    assert changes["רמה"] == [None, "גבוה"] and changes["צבעים"] == [None, ["אדום", "כחול"]]
    assert changes["אחראי"] == [None, "דנה לוי"] and changes["כמות"] == [None, 4.0]
    assert changes["אושר"] == [None, False] and changes["מועד"] == [None, "2026-05-01"]
    env.set({single: ids[1], multi: [mids[0]], num: None})
    last = changes_of(audit_rows(env.session.conn, env.kind, env.entity, "field_values_set")[-1])
    assert last == {"רמה": ["גבוה", "נמוך"], "צבעים": [["אדום", "כחול"], ["אדום"]], "כמות": [4.0, None]}


def test_reason_is_recorded(env):
    fid = env.field("text")
    wt.set_values(env.session, env.kind, env.entity, {fid: "x"}, reason="תיקון לפי בקשה")
    assert audit_rows(env.session.conn, env.kind, env.entity, "field_values_set")[0]["reason"] == "תיקון לפי בקשה"


# ============================================================================================ required fields


def _required_set(env):
    """Fields in position order: A req text, B req bool, C req multichoice, D optional, E req number, F archived."""
    a = env.field("text", "א", required=True)
    b = env.field("bool", "ב", required=True)
    c, cids = env.choice_field(["x", "y"], multi=True, label="ג", required=True)
    d = env.field("text", "ד")
    e = env.field("number", "ה", required=True)
    f = env.field("text", "ו", required=True)
    wt.archive_field(env.session, f)
    return {"A": a, "B": b, "C": c, "D": d, "E": e, "F": f, "cids": cids}


def _missing(env, field_ids=None, entity=None):
    return [s.id for s in wt.missing_required(env.session.conn, env.kind, entity or env.entity, field_ids)]


def test_missing_required_reports_unmet_required_fields_in_position_order(env):
    f = _required_set(env)
    assert _missing(env) == [f["A"], f["B"], f["C"], f["E"]]  # D is optional, F is archived
    assert all(isinstance(s, wt.FieldSpec) for s in wt.missing_required(env.session.conn, env.kind, env.entity))
    env.set({f["A"]: "x", f["B"]: False, f["E"]: 0})  # False and 0 are values
    assert _missing(env) == [f["C"]]
    env.set({f["C"]: [f["cids"][0]]})
    assert _missing(env) == []
    env.set({f["C"]: []})  # an empty multichoice is not a value
    assert _missing(env) == [f["C"]]


def test_saving_is_never_blocked_by_required_fields(env):
    f = _required_set(env)
    env.set({f["D"]: "טיוטה"})  # a draft with almost nothing filled in is saved
    assert env.get() == {f["D"]: "טיוטה"}
    env.set({f["A"]: "x"})
    env.set({f["A"]: None})  # a required value can be cleared again
    assert env.get() == {f["D"]: "טיוטה"}
    late = env.field("text", "מאוחר", required=True)  # becoming required later does not break existing records
    assert late in _missing(env)


def test_missing_required_with_explicit_field_ids(env):
    f = _required_set(env)
    assert _missing(env, [f["D"]]) == [f["D"]]  # a stage may demand a field that is optional elsewhere
    assert _missing(env, [f["E"], f["A"]]) == [f["A"], f["E"]]  # reported in position order
    assert _missing(env, (f["A"],)) == [f["A"]]
    assert _missing(env, iter([f["B"]])) == [f["B"]]
    assert _missing(env, []) == []
    env.set({f["D"]: "x", f["A"]: "y"})
    assert _missing(env, [f["D"], f["A"]]) == []
    assert _missing(env, [f["F"]]) == []  # an archived field is neither demanded nor reported


def test_missing_required_with_foreign_or_unknown_field_ids(env):
    _required_set(env)
    foreign = make_field(env.session, make_type(env.session), "text", "זר")
    with refuses("fieldvalue_not_applicable") as info:
        wt.missing_required(env.session.conn, env.kind, env.entity, [foreign])
    assert "זר" in info.value.user_message()
    with refuses("fieldvalue_not_applicable"):
        wt.missing_required(env.session.conn, env.kind, env.entity, [99999])


def test_missing_required_for_records_without_a_type(env):
    fid = env.field("text", required=True)
    untyped = make_entity(env.session, env.kind, None)
    assert _missing(env, entity=untyped) == []
    with refuses("fieldvalue_not_applicable"):
        wt.missing_required(env.session.conn, env.kind, untyped, [fid])


def test_missing_required_validates_its_inputs(env):
    with refuses("entity_not_found"):
        wt.missing_required(env.session.conn, env.kind, 99999)
    with refuses("invalid_value"):
        wt.missing_required(env.session.conn, "step", env.entity)


def test_require_complete_raises_a_hebrew_message_listing_the_gaps(env):
    f = _required_set(env)
    with refuses("fieldvalue_required_missing") as info:
        wt.require_complete(env.session.conn, env.kind, env.entity)
    message = info.value.user_message()
    assert "א, ב, ג, ה" in message and "ד" not in message.split(": ")[1]
    assert info.value.params["field_ids"] == (f["A"], f["B"], f["C"], f["E"])
    env.set({f["A"]: "x", f["B"]: True, f["C"]: [f["cids"][0]], f["E"]: 1})
    wt.require_complete(env.session.conn, env.kind, env.entity)  # complete: returns quietly
    with refuses("fieldvalue_required_missing"):
        wt.require_complete(env.session.conn, env.kind, env.entity, [f["D"]])


# ============================================================================================ defaults


def test_default_values_resolve_choices_and_skip_dead_references(env):
    person = make_person(env.session)
    text = env.field("text", default="ברירת מחדל")
    number = env.field("number", default=3, rules={"min": 0})
    flag = env.field("bool", default=False)
    who = env.field("person", default=person)
    single, ids = env.choice_field()
    multi, mids = env.choice_field(multi=True)
    wt.update_field(env.session, single, default="c2")
    wt.update_field(env.session, multi, default=["c1", "c3"])
    env.field("text")  # no default
    dead = env.field("text", default="x")
    wt.archive_field(env.session, dead)
    assert wt.default_values(env.session.conn, env.type_id) == {
        text: "ברירת מחדל", number: 3.0, flag: False, who: person, single: ids[1], multi: (mids[0], mids[2]),
    }  # fmt: skip
    # references that died after the default was set are skipped, never raised
    env.session.conn.execute("UPDATE field_choice SET archived_at = '2026-01-01T00:00:00Z' WHERE id = ?", (ids[1],))
    env.session.conn.execute("UPDATE person SET archived_at = '2026-01-01T00:00:00Z' WHERE id = ?", (person,))
    got = wt.default_values(env.session.conn, env.type_id)
    assert single not in got and who not in got and got[text] == "ברירת מחדל"
    assert wt.default_values(env.session.conn, make_type(env.session)) == {}
    with refuses("entity_not_found"):
        wt.default_values(env.session.conn, 99999)


def test_apply_defaults_fills_only_empty_fields(env):
    text = env.field("text", default="ברירת מחדל")
    number = env.field("number", default=3)
    flag = env.field("bool", default=True)
    env.field("text")
    env.set({number: 9})
    assert wt.apply_defaults(env.session, env.kind, env.entity) == {
        text: (None, "ברירת מחדל"), flag: (None, True),
    }  # fmt: skip
    assert env.get() == {text: "ברירת מחדל", number: 9.0, flag: True}  # the existing 9 was not overwritten
    env.set({text: "ערכתי"})
    assert wt.apply_defaults(env.session, env.kind, env.entity) == {}  # idempotent, keeps edits
    assert env.get()[text] == "ערכתי"


def test_apply_defaults_edge_cases(env):
    env.field("text", default="x")
    untyped = make_entity(env.session, env.kind, None)
    assert wt.apply_defaults(env.session, env.kind, untyped) == {}
    with refuses("entity_not_found"):
        wt.apply_defaults(env.session, env.kind, 99999)
    with refuses("invalid_value"):
        wt.apply_defaults(env.session, "step", env.entity)
    archived = make_entity(env.session, env.kind, env.type_id)
    env.session.conn.execute("UPDATE " + env.kind + " SET archived_at = '2026-01-01T00:00:00Z' WHERE id = ?", (archived,))  # noqa: S608
    with refuses("worktype_archived_edit"):
        wt.apply_defaults(env.session, env.kind, archived)


# ============================================================================================ database invariants

TABLES = [("task", "task_field_value", "task_field_choice", "task_id"),
          ("project", "project_field_value", "project_field_choice", "project_id")]  # fmt: skip
GOOD_COLUMN = {
    "text": "v_text", "longtext": "v_text", "number": "v_num", "date": "v_date", "bool": "v_bool",
    "person": "v_person_id", "choice": "v_choice_id", "resource": "v_resource_id",
}  # fmt: skip
SAMPLE = {
    "v_text": "x", "v_num": 1.5, "v_date": "2026-01-01", "v_bool": 1, "v_person_id": "person",
    "v_choice_id": "choice", "v_resource_id": 7,
}  # fmt: skip


def _raw_insert(conn, table, fk, entity, field_id, **columns):
    names = ", ".join([fk, "field_id", *columns])
    marks = ", ".join("?" for _ in range(len(columns) + 2))
    conn.execute(f"INSERT INTO {table} ({names}) VALUES ({marks})", (entity, field_id, *columns.values()))  # noqa: S608


@pytest.fixture(params=TABLES, ids=["task", "project"])
def db(request, shared):
    session = shared
    kind, table, choice_table, fk = request.param
    wid = make_type(session, applies_project=True)
    entity = make_entity(session, kind, wid)
    person = make_person(session)
    fields = {t_: make_field(session, wid, t_) for t_ in FIELD_TYPES}
    choice = wt.add_choice(session, fields["choice"], "בחירה")
    multi_choice = wt.add_choice(session, fields["multichoice"], "בחירה מרובה")
    other_choice = wt.add_choice(session, make_field(session, wid, "choice"), "של שדה אחר")
    return {
        "conn": session.conn, "table": table, "choice_table": choice_table, "fk": fk, "entity": entity, "type": wid,
        "fields": fields, "person": person, "choice": choice, "multi_choice": multi_choice, "other": other_choice,
        "session": session,
    }  # fmt: skip


def _db_rows(db, *, choices: bool = False) -> int:
    return _count(db["conn"], db["choice_table"] if choices else db["table"], db["fk"], db["entity"])


def _sample(db, column):
    return {"person": db["person"], "choice": db["choice"]}.get(SAMPLE[column], SAMPLE[column])


@pytest.mark.parametrize("data_type", sorted(GOOD_COLUMN))
def test_db_accepts_each_type_in_its_own_column(db, data_type):
    column = GOOD_COLUMN[data_type]
    _raw_insert(db["conn"], db["table"], db["fk"], db["entity"], db["fields"][data_type], **{column: _sample(db, column)})


@pytest.mark.parametrize(
    ("data_type", "wrong_column"),
    [(t_, c) for t_, good in sorted(GOOD_COLUMN.items()) for c in sorted(set(GOOD_COLUMN.values()) - {good})],
)
def test_db_rejects_a_value_in_the_wrong_typed_column(db, data_type, wrong_column):
    with pytest.raises(sqlite3.IntegrityError, match="field_type_mismatch"):
        _raw_insert(
            db["conn"], db["table"], db["fk"], db["entity"], db["fields"][data_type],
            **{wrong_column: _sample(db, wrong_column)},
        )  # fmt: skip
    assert _db_rows(db) == 0


def test_db_rejects_multichoice_in_the_single_value_table(db):
    for column in ("v_text", "v_choice_id"):
        with pytest.raises(sqlite3.IntegrityError, match="field_type_mismatch"):
            _raw_insert(
                db["conn"], db["table"], db["fk"], db["entity"], db["fields"]["multichoice"],
                **{column: _sample(db, column)},
            )  # fmt: skip


def test_db_rejects_zero_or_several_typed_columns(db):
    field = db["fields"]["text"]
    with pytest.raises(sqlite3.IntegrityError):
        _raw_insert(db["conn"], db["table"], db["fk"], db["entity"], field, v_text=None)  # an absence is no row
    with pytest.raises(sqlite3.IntegrityError):
        _raw_insert(db["conn"], db["table"], db["fk"], db["entity"], field, v_text="x", v_num=1.0)
    with pytest.raises(sqlite3.IntegrityError):
        _raw_insert(db["conn"], db["table"], db["fk"], db["entity"], field, v_text="x", v_bool=1, v_resource_id=3)


def test_db_update_cannot_move_a_value_to_the_wrong_column(db):
    field = db["fields"]["number"]
    _raw_insert(db["conn"], db["table"], db["fk"], db["entity"], field, v_num=1.0)
    sql = "UPDATE " + db["table"] + " SET v_num = NULL, v_text = 'x' WHERE " + db["fk"] + " = ?"
    with pytest.raises(sqlite3.IntegrityError, match="field_type_mismatch"):
        db["conn"].execute(sql, (db["entity"],))
    assert db["conn"].execute("SELECT v_num FROM " + db["table"] + " WHERE " + db["fk"] + " = ?", (db["entity"],)).fetchone()[0] == 1.0


def test_db_choice_must_belong_to_its_field(db):
    field = db["fields"]["choice"]
    with pytest.raises(sqlite3.IntegrityError, match="field_choice_mismatch"):
        _raw_insert(db["conn"], db["table"], db["fk"], db["entity"], field, v_choice_id=db["other"])
    _raw_insert(db["conn"], db["table"], db["fk"], db["entity"], field, v_choice_id=db["choice"])
    sql = "UPDATE " + db["table"] + " SET v_choice_id = ? WHERE " + db["fk"] + " = ?"
    with pytest.raises(sqlite3.IntegrityError, match="field_choice_mismatch"):
        db["conn"].execute(sql, (db["other"], db["entity"]))
    with pytest.raises(sqlite3.IntegrityError):  # an id that does not exist at all
        db["conn"].execute(sql, (99999, db["entity"]))


def test_db_multichoice_rows_only_for_multichoice_fields_and_own_choices(db):
    conn, table, fk = db["conn"], db["choice_table"], db["fk"]
    insert = "INSERT INTO " + table + " (" + fk + ", field_id, choice_id) VALUES (?, ?, ?)"
    multi = db["fields"]["multichoice"]
    for field in ("choice", "text", "person"):  # a (single) choice field has its value in the other table
        with pytest.raises(sqlite3.IntegrityError, match="field_type_mismatch"):
            conn.execute(insert, (db["entity"], db["fields"][field], db["choice"]))
    with pytest.raises(sqlite3.IntegrityError, match="field_choice_mismatch"):
        conn.execute(insert, (db["entity"], multi, db["choice"]))  # a choice of another field
    conn.execute(insert, (db["entity"], multi, db["multi_choice"]))
    with pytest.raises(sqlite3.IntegrityError):  # primary key: one row per (record, field, choice)
        conn.execute(insert, (db["entity"], multi, db["multi_choice"]))
    update = "UPDATE " + table + " SET choice_id = ? WHERE " + fk + " = ?"
    with pytest.raises(sqlite3.IntegrityError, match="field_choice_mismatch"):
        conn.execute(update, (db["choice"], db["entity"]))


def test_db_value_primary_key_and_column_checks(db):
    conn, field = db["conn"], db["fields"]["date"]
    with pytest.raises(sqlite3.IntegrityError):
        _raw_insert(conn, db["table"], db["fk"], db["entity"], field, v_date="2026-02-30")
    with pytest.raises(sqlite3.IntegrityError):
        _raw_insert(conn, db["table"], db["fk"], db["entity"], field, v_date="1/1/2026")
    with pytest.raises(sqlite3.IntegrityError):
        _raw_insert(conn, db["table"], db["fk"], db["entity"], db["fields"]["bool"], v_bool=2)
    _raw_insert(conn, db["table"], db["fk"], db["entity"], field, v_date="2026-02-28")
    with pytest.raises(sqlite3.IntegrityError):
        _raw_insert(conn, db["table"], db["fk"], db["entity"], field, v_date="2026-03-01")


def test_db_restricts_deleting_what_values_point_to(db):
    conn = db["conn"]
    _raw_insert(conn, db["table"], db["fk"], db["entity"], db["fields"]["choice"], v_choice_id=db["choice"])
    _raw_insert(conn, db["table"], db["fk"], db["entity"], db["fields"]["person"], v_person_id=db["person"])
    conn.execute(
        "INSERT INTO " + db["choice_table"] + " (" + db["fk"] + ", field_id, choice_id) VALUES (?, ?, ?)",
        (db["entity"], db["fields"]["multichoice"], db["multi_choice"]),
    )
    for sql, params in [
        ("DELETE FROM field_choice WHERE id = ?", (db["choice"],)),  # a choice that is in use
        ("DELETE FROM field_choice WHERE id = ?", (db["multi_choice"],)),
        ("DELETE FROM field_definition WHERE id = ?", (db["fields"]["choice"],)),  # a field that has values
        ("DELETE FROM field_definition WHERE id = ?", (db["fields"]["multichoice"],)),
        ("DELETE FROM person WHERE id = ?", (db["person"],)),
    ]:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(sql, params)
    assert _db_rows(db) == 2 and _db_rows(db, choices=True) == 1


def test_deleting_a_record_removes_its_values_but_not_the_definitions(db):
    conn = db["conn"]
    _raw_insert(conn, db["table"], db["fk"], db["entity"], db["fields"]["text"], v_text="x")
    conn.execute(
        "INSERT INTO " + db["choice_table"] + " (" + db["fk"] + ", field_id, choice_id) VALUES (?, ?, ?)",
        (db["entity"], db["fields"]["multichoice"], db["multi_choice"]),
    )
    conn.execute("DELETE FROM " + db["table"].removesuffix("_field_value") + " WHERE id = ?", (db["entity"],))
    assert _db_rows(db) == 0 and _db_rows(db, choices=True) == 0
    kept = conn.execute("SELECT COUNT(*) FROM field_choice WHERE id IN (?, ?, ?)", (db["choice"], db["multi_choice"], db["other"]))
    assert kept.fetchone()[0] == 3
    assert _count(conn, "field_definition", "work_type_id", db["type"]) == len(FIELD_TYPES) + 1


def test_the_service_only_ever_produces_rows_the_database_accepts(env):
    """Every value written through the service passes the DB triggers (checked by writing all types twice)."""
    person = make_person(env.session)
    single, ids = env.choice_field()
    multi, mids = env.choice_field(multi=True)
    fields = {t_: env.field(t_) for t_ in FIELD_TYPES if t_ not in ("choice", "multichoice")}
    sample = {"text": "x", "longtext": "y", "number": 1, "date": "2026-01-01", "bool": True, "person": person, "resource": 3}
    first = {fields[t_]: v for t_, v in sample.items()} | {single: ids[0], multi: mids}
    second = {fields["text"]: "z", fields["number"]: 2, fields["bool"]: False, single: ids[1], multi: [mids[0]]}
    env.set(first)
    env.set(second)
    env.set({fid: None for fid in first})
    assert env.rows() == 0 and env.choice_rows() == 0


# ============================================================================================ hardening (review round)

INT64_MAX = 2**63 - 1
LONE_SURROGATES = ["\ud800", "ab\udc00", "\udfffא", "😀\ud83d"]


@pytest.mark.parametrize(
    ("data_type", "rules", "stored", "tightened", "same_as_stored", "attempt"),
    [
        ("number", {"max": 100}, 80, {"max": 50}, ["80", " 80 ", 80, 80.0], 90),
        ("number", {"min": 0}, 3, {"min": 10}, ["3", 3.0], 4),
        ("number", {}, 2.5, {"min": 3, "max": 4}, ["2.5", 2.5], 2.6),
        ("text", {"max_length": 20}, "אורך שמונה-עשרה!", {"max_length": 5}, ["אורך שמונה-עשרה!", "  אורך שמונה-עשרה!  "], "abcdef"),
        ("longtext", {}, "טקסט ארוך מאוד", {"max_length": 3}, ["טקסט ארוך מאוד"], "abcd"),
        ("date", {}, "2024-01-01", {"min": "2025-01-01"}, ["2024-01-01", date(2024, 1, 1), " 2024-01-01 "], "2024-06-01"),
        ("date", {}, "2024-01-01", {"max": "2023-01-01"}, ["2024-01-01"], "2024-01-02"),
    ],
)  # fmt: skip
def test_an_unchanged_value_is_accepted_after_the_rules_were_tightened(
    env, data_type, rules, stored, tightened, same_as_stored, attempt
):
    """Rules never rewrite stored values, so re-submitting the stored value (in any spelling that normalises to it)
    must not fail, while any CHANGED value is checked against the new rules."""
    fid, other = env.field(data_type, rules=rules), env.field("text")
    env.set({fid: stored})
    wt.update_field(env.session, fid, rules=tightened)
    audits = audit_count(env.session.conn)
    for raw in same_as_stored:
        assert env.set({fid: raw}) == {}  # a no-op: nothing written, nothing audited
    assert audit_count(env.session.conn) == audits
    changed = env.set({fid: same_as_stored[0], other: "הערה חדשה"})  # the form re-submits every field
    assert list(changed) == [other]  # only the field that really changed is written (and audited)
    assert env.get()[other] == "הערה חדשה"
    assert list(changes_of(audit_rows(env.session.conn, env.kind, env.entity, "field_values_set")[-1])) == [
        wt.get_field(env.session.conn, other).label
    ]
    with pytest.raises(wt.ValidationError):
        env.set({fid: attempt})
    assert env.get()[fid] == (float(stored) if data_type == "number" else stored)


def test_a_cleared_value_is_checked_again_when_it_is_set_later(env):
    """The exemption is for the value that is stored right now: clearing and re-entering it goes through the rules."""
    fid = env.field("number", rules={"max": 100})
    env.set({fid: 80})
    wt.update_field(env.session, fid, rules={"max": 50})
    env.set({fid: None})
    with refuses("fieldvalue_too_large"):
        env.set({fid: 80})
    assert env.rows() == 0


def test_an_unchanged_value_still_has_to_be_a_value_of_the_right_type(env):
    """Format/type checks are not rules: a different spelling that fails them is refused as before."""
    fid = env.field("number", rules={"max": 100})
    env.set({fid: 80})
    wt.update_field(env.session, fid, rules={"max": 50})
    for raw in ("80x", "eighty", True, [80], float("nan")):
        with refuses("fieldvalue_type"):
            env.set({fid: raw})
    assert env.get() == {fid: 80.0}


def test_defaults_are_not_exempt_from_the_rules(env):
    """A default is a new value for every record, so a default that no longer fits the tightened rules is skipped
    (and tightening the rules around an existing default is refused up front)."""
    fid = env.field("number", rules={"max": 100}, default=80)
    with refuses("fieldvalue_too_large"):
        wt.update_field(env.session, fid, rules={"max": 50})
    assert wt.default_values(env.session.conn, env.type_id) == {fid: 80.0}


@pytest.mark.parametrize("data_type", ["text", "longtext"])
@pytest.mark.parametrize("raw", LONE_SURROGATES)
def test_text_with_a_lone_surrogate_is_refused_and_nothing_is_written(env, data_type, raw):
    fid, other = env.field(data_type), env.field("text")
    env.set({other: "קיים"})
    audits = audit_count(env.session.conn)
    with refuses("fieldvalue_type"):
        env.set({fid: raw, other: "חדש"})
    assert env.get() == {other: "קיים"} and audit_count(env.session.conn) == audits


@pytest.mark.parametrize("data_type", ["text", "longtext"])
def test_a_default_with_a_lone_surrogate_is_refused(env, data_type):
    with refuses("fieldvalue_type"):
        env.field(data_type, default="\ud800")
    assert wt.describe_fields(env.session.conn, env.type_id) == []


@pytest.mark.parametrize("data_type", ["person", "resource"])
@pytest.mark.parametrize("raw", [2**63, 2**64, 10**30, -1, 0])
def test_ids_outside_the_database_range_are_refused_as_values(env, data_type, raw):
    fid = env.field(data_type)
    audits = audit_count(env.session.conn)
    with pytest.raises(wt.ValidationError):
        env.set({fid: raw})
    assert env.get() == {} and audit_count(env.session.conn) == audits


def test_the_largest_storable_resource_id_round_trips(env):
    fid = env.field("resource")
    env.set({fid: INT64_MAX})
    assert env.get() == {fid: INT64_MAX} and env.raw(fid)["v_resource_id"] == INT64_MAX
    env.set({fid: INT64_MAX - 1})
    assert env.get() == {fid: INT64_MAX - 1}


def test_the_largest_database_int_is_an_unknown_person_not_an_overflow(env):
    fid = env.field("person")
    with refuses("entity_not_found"):
        env.set({fid: INT64_MAX})


def test_a_resource_default_that_cannot_be_stored_is_refused_at_creation(env):
    with refuses("fieldvalue_type"):
        env.field("resource", default=2**63)
    fid = env.field("resource", default=INT64_MAX)
    assert wt.apply_defaults(env.session, env.kind, env.entity) == {fid: (None, INT64_MAX)}


@pytest.mark.parametrize("entity_id", [True, False, "1", "x", 1.0, None, [1], {"id": 1}, object()])
def test_entity_ids_must_be_real_integers(env, entity_id):
    """``True`` used to be accepted as id 1 and strings / floats matched by SQLite affinity: they must be refused."""
    fid = env.field("text")
    first = make_entity(env.session, env.kind, env.type_id)
    audits = audit_count(env.session.conn)
    calls = (
        lambda: wt.set_values(env.session, env.kind, entity_id, {fid: "oops"}),
        lambda: wt.get_values(env.session.conn, env.kind, entity_id),
        lambda: wt.entity_fields(env.session.conn, env.kind, entity_id),
        lambda: wt.missing_required(env.session.conn, env.kind, entity_id),
        lambda: wt.apply_defaults(env.session, env.kind, entity_id),
    )
    for call in calls:
        with refuses("invalid_value"):
            call()
    assert audit_count(env.session.conn) == audits
    assert env.get(first) == {} and env.get() == {}


def test_a_bool_is_not_record_number_one(bare_session):
    type_id = make_type(bare_session)
    fid = make_field(bare_session, type_id, "text")
    task = make_task(bare_session, type_id)
    assert task == 1
    with refuses("invalid_value"):
        wt.set_values(bare_session, "task", True, {fid: "oops"})
    assert wt.get_values(bare_session.conn, "task", task) == {}


@pytest.mark.parametrize("entity_id", [0, -1, 2**63, 2**64, -(2**63) - 1, 10**30])
def test_entity_ids_no_row_can_have_are_not_found(env, entity_id):
    fid = env.field("text")
    for call in (
        lambda: wt.set_values(env.session, env.kind, entity_id, {fid: "x"}),
        lambda: wt.get_values(env.session.conn, env.kind, entity_id),
        lambda: wt.entity_fields(env.session.conn, env.kind, entity_id),
        lambda: wt.missing_required(env.session.conn, env.kind, entity_id),
        lambda: wt.apply_defaults(env.session, env.kind, entity_id),
    ):
        with refuses("entity_not_found"):
            call()


@pytest.mark.parametrize("ref", [2**63, 2**70, -(2**63) - 1, 0, -1])
def test_field_ids_no_row_can_have_are_unknown_fields(env, ref):
    with refuses("fieldvalue_unknown_field"):
        env.set({ref: "x"})
    assert env.get() == {}


@pytest.mark.parametrize("field_ids", [[2**63], [2**70, 1], [-(2**63) - 1], [0], [-1]])
def test_missing_required_names_ids_no_field_can_have(env, field_ids):
    with refuses("fieldvalue_not_applicable"):
        wt.missing_required(env.session.conn, env.kind, env.entity, field_ids)


@pytest.mark.parametrize("field_ids", [5, "12", b"1", object(), [True], ["1"], [1.5], [None], [[1]], [{"a": 1}]])
def test_missing_required_refuses_garbage_field_ids(env, field_ids):
    with refuses("invalid_value"):
        wt.missing_required(env.session.conn, env.kind, env.entity, field_ids)
    with refuses("invalid_value"):
        wt.require_complete(env.session.conn, env.kind, env.entity, field_ids)


def test_missing_required_accepts_any_iterable_of_ids(env):
    a, b = env.field("text"), env.field("text")
    assert [s.id for s in wt.missing_required(env.session.conn, env.kind, env.entity, (i for i in (b, a)))] == [a, b]
    assert [s.id for s in wt.missing_required(env.session.conn, env.kind, env.entity, {a})] == [a]


# ---- reason (audit text) and the record's updated_at

OLD_STAMP = "2000-01-01T00:00:00.000000Z"


def _updated_at(env, entity: int | None = None) -> str:
    row = env.session.conn.execute(
        "SELECT updated_at FROM " + env.kind + " WHERE id = ?", (entity or env.entity,)  # noqa: S608
    ).fetchone()
    return row[0]


def _age(env, entity: int | None = None) -> None:
    env.session.conn.execute(
        "UPDATE " + env.kind + " SET updated_at = ? WHERE id = ?", (OLD_STAMP, entity or env.entity)  # noqa: S608
    )


@pytest.mark.parametrize("reason", ["\ud800", "x\x00y", 5, b"x", ["x"]])
def test_a_reason_that_cannot_be_stored_is_refused_before_anything_is_written(env, reason):
    fid = env.field("text")
    audits = audit_count(env.session.conn)
    with refuses("invalid_value"):
        wt.set_values(env.session, env.kind, env.entity, {fid: "x"}, reason=reason)
    assert env.get() == {} and audit_count(env.session.conn) == audits


def test_the_reason_is_trimmed_and_a_blank_one_is_not_recorded(env):
    fid = env.field("text")
    wt.set_values(env.session, env.kind, env.entity, {fid: "א"}, reason="  תיקון  ")
    wt.set_values(env.session, env.kind, env.entity, {fid: "ב"}, reason="   ")
    wt.set_values(env.session, env.kind, env.entity, {fid: "ג"})
    reasons = [r["reason"] for r in audit_rows(env.session.conn, env.kind, env.entity, "field_values_set")]
    assert reasons == ["תיקון", None, None]


def test_the_reason_length_boundary(env):
    fid = env.field("text")
    wt.set_values(env.session, env.kind, env.entity, {fid: "א"}, reason="ש" * 1000)
    with refuses("too_long"):
        wt.set_values(env.session, env.kind, env.entity, {fid: "ב"}, reason="ש" * 1001)
    assert env.get() == {fid: "א"}


def test_setting_values_moves_the_records_updated_at(env):
    fid = env.field("text")
    _age(env)
    env.set({fid: "חדש"})
    assert _updated_at(env) > OLD_STAMP
    assert len(audit_rows(env.session.conn, env.kind, env.entity, "field_values_set")) == 1
    assert audit_rows(env.session.conn, env.kind, env.entity, "updated") == []  # one audit row, not two


def test_updated_at_is_left_alone_when_nothing_changes_or_the_call_is_refused(env):
    fid = env.field("number", rules={"max": 5})
    env.set({fid: 3})
    _age(env)
    assert env.set({fid: 3}) == {} and env.set({}) == {}  # no change
    assert _updated_at(env) == OLD_STAMP
    with refuses("fieldvalue_too_large"):
        env.set({fid: 9})
    assert _updated_at(env) == OLD_STAMP
    env.set({fid: None})  # clearing is a change
    assert _updated_at(env) > OLD_STAMP


def test_only_the_edited_record_is_touched(env):
    fid = env.field("text")
    other = env.other_entity()
    _age(env)
    _age(env, other)
    env.set({fid: "x"})
    assert _updated_at(env) > OLD_STAMP and _updated_at(env, other) == OLD_STAMP


def test_updated_at_rolls_back_with_a_failing_audit_write(env, monkeypatch):
    fid = env.field("text")
    _age(env)

    def record(*args, **kwargs):
        raise RuntimeError("forced failure")

    monkeypatch.setattr(env.session, "record", record)
    with pytest.raises(RuntimeError, match="forced failure"):
        env.set({fid: "x"})
    monkeypatch.undo()
    assert env.rows() == 0 and _updated_at(env) == OLD_STAMP


def test_apply_defaults_also_moves_updated_at(env):
    env.field("text", default="ברירת מחדל")
    _age(env)
    wt.apply_defaults(env.session, env.kind, env.entity)
    assert _updated_at(env) > OLD_STAMP


def test_an_unforeseen_driver_refusal_becomes_a_hebrew_error_and_rolls_back(env, monkeypatch):
    """Last line of defence (``_guard``): a driver OverflowError / UnicodeEncodeError that no validator predicted is
    a ValidationError with a Hebrew message, and the transaction is rolled back."""
    fid = env.field("text")
    _age(env)
    for failure in (OverflowError("Python int too large"), UnicodeEncodeError("utf-8", "\ud800", 0, 1, "surrogates")):

        def explode(*args, _failure=failure, **kwargs):
            raise _failure

        monkeypatch.setattr(wt, "_write_value", explode)
        with refuses("invalid_value"):
            env.set({fid: "x"})
        monkeypatch.undo()
        assert env.rows() == 0 and _updated_at(env) == OLD_STAMP and not env.session.conn.in_transaction
    env.set({fid: "x"})  # the session still works
    assert env.get() == {fid: "x"}


@pytest.mark.parametrize("digits", [31, 4300, 4301, 20000])
def test_absurdly_large_integers_never_crash_a_message(env, digits):
    """``str()`` of an integer with more than 4300 digits raises ValueError: field references of that size must still
    come back as a Hebrew refusal."""
    huge = 10**digits
    with refuses("fieldvalue_unknown_field"):
        env.set({huge: "x"})
    with refuses("fieldvalue_unknown_field"):
        env.set({-huge: "x"})
    with refuses("fieldvalue_not_applicable"):
        wt.missing_required(env.session.conn, env.kind, env.entity, [huge])
    with refuses("entity_not_found"):
        wt.get_values(env.session.conn, env.kind, huge)
    fid = env.field("number")
    if digits > 308:  # 10**31 is a perfectly good number; beyond the float range it is not
        with refuses("fieldvalue_type"):
            env.set({fid: huge})
    rid, pid = env.field("resource"), env.field("person")
    with refuses("fieldvalue_type"):
        env.set({rid: huge})
    with refuses("fieldvalue_type"):
        env.set({pid: huge})
    assert env.get() == {}
