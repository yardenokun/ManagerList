"""Workflow template import/export: validated, local, inert (no executable content, atomic, strict).

Part 1 covers the YAML text layer (round trips, size/complexity caps, malicious documents), part 2 the strict
schema (every refusal path), part 3 import into a workspace (names, required fields, atomicity, read-only) and part 4
the static guarantees (only safe YAML entry points, catalog coverage).
"""

from __future__ import annotations

import ast
import copy
import dataclasses
import datetime
import hashlib
import os
import pathlib
import random
import re
import sys
import time
import unicodedata

import pytest
from helpers_workflow import (
    audit_ops,
    build_experiments,
    build_lifecycle,
    make_linear,
    make_work_type,
    row_counts,
    stage_by_key,
)

from researchmanager.core import workflow_defs as wd
from researchmanager.core import workflow_io as wio
from researchmanager.core import workspace as ws
from researchmanager.core.workflow_io import (
    DETAIL_MAX,
    FORMAT_ID,
    MAX_BYTES,
    MAX_DEPTH,
    MAX_NODES,
    PATH_DISPLAY_MAX,
    SCHEMA_VERSION,
    ImportResult,
    MissingField,
    WorkflowImportError,
    dump_yaml,
    export_definition,
    import_definition,
    load_yaml,
    read_template_file,
    validate_template,
    write_template_file,
)
from researchmanager.errors import ReadOnlyWorkspace, RMError, ValidationError
from researchmanager.i18n import t
from researchmanager.i18n.he import STRINGS

WORK_TYPE = "סוג עבודה"
HEBREW = re.compile(r"[\u0590-\u05ff]")


@pytest.fixture
def s(bare_session):
    """Writable session on an unseeded workspace."""
    return bare_session


@pytest.fixture
def s2(make_workspace):
    """A second, independent workspace (to move templates between workspaces)."""
    session = ws.open_workspace(make_workspace(seed=None), read_only=False, actor="בודק")
    yield session
    session.close()


def template() -> dict:
    """A small valid template that uses every element kind (fresh copy on every call)."""
    return {
        "format": FORMAT_ID,
        "schema_version": SCHEMA_VERSION,
        "name": "תבנית בדיקה",
        "description": "תיאור\nבשתי שורות",
        "stages": [
            {"key": "start", "name": "התחלה", "initial": True, "duration_days": 2, "owner": "אחראי", "color": "#A1B2C3"},
            {
                "key": "work",
                "name": "עבודה",
                "description": "עבודה שוטפת",
                "duration_basis": "workdays",
                "reviewer": "בודק",
                "entry_criteria": "תנאי כניסה",
                "exit_criteria": "תנאי יציאה",
                "require_steps_done": True,
                "required_fields": [{"work_type": WORK_TYPE, "key": "fk"}],
                "gates": [
                    {
                        "name": "שער", "kind": "approval", "applies_on": "entry", "description": "פירוט שער",
                        "allow_override": True, "approver": "מאשר",
                    }
                ],
                "deliverables": [{"name": "תוצר", "description": "פירוט תוצר", "required": False}],
                "steps": [{"name": "צעד", "description": "פירוט צעד", "weight": 1.5}],
            },
            {"key": "done", "name": "סיום", "terminal": True},
        ],
        "transitions": [
            {"from": "start", "to": "work", "kind": "advance", "label": "קדימה", "requires_reason": True},
            {"from": "work", "to": "done", "kind": "advance"},
            {"from": "done", "to": "work", "kind": "reopen", "requires_reason": True},
            {"from": "work", "to": "work", "kind": "rework"},
        ],
    }


DROP = object()


def mutated(path: tuple, value: object) -> dict:
    """``template()`` with the value at ``path`` replaced (or removed when ``value`` is ``DROP``)."""
    data = template()
    node = data
    for step in path[:-1]:
        node = node[step]
    if value is DROP:
        del node[path[-1]]
    else:
        node[path[-1]] = value
    return data


def dotted(path: tuple) -> str:
    out = ""
    for step in path:
        out += f"[{step}]" if isinstance(step, int) else (f".{step}" if out else step)
    return out


def invalid(data: object, code: str, reason: str, where: str | None = None, note: object = "") -> WorkflowImportError:
    with pytest.raises(WorkflowImportError) as err:
        validate_template(data)
    e = err.value
    assert (e.code, e.reason_code) == (code, reason), (ascii(note), e.code, e.reason_code, e.path)
    if where is not None:
        assert e.path == where, (ascii(note), e.path)
    return e


def refuses(code: str, fn, *args, **kwargs) -> ValidationError:
    with pytest.raises(ValidationError) as err:
        fn(*args, **kwargs)
    assert err.value.code == code, (err.value.code, err.value.detail)
    return err.value


def assert_plain(value: object, path: str = "$") -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            assert type(key) is str, path
            assert_plain(item, f"{path}.{key}")
    elif isinstance(value, list):
        for i, item in enumerate(value):
            assert_plain(item, f"{path}[{i}]")
    else:
        assert value is None or type(value) in (str, bool, int, float), (path, type(value))


def describe(conn, version_id: int):
    return wd.describe_version(conn, version_id)


def lineages(described) -> set:
    """Lineage ids of every gate and deliverable in a described version."""
    return {g.lineage for st in described.stages for g in st.gates} | {
        x.lineage for st in described.stages for x in st.deliverables
    }


# ================================================================================================== export

EXPECTED_ROOT = ["format", "schema_version", "name", "description", "stages", "transitions"]
EXPECTED_STAGE = [
    "key", "name", "description", "optional", "initial", "terminal", "duration_days", "duration_basis", "owner",
    "reviewer", "entry_criteria", "exit_criteria", "require_steps_done", "color", "required_fields", "gates",
    "deliverables", "steps",
]
EXPECTED_GATE = ["name", "kind", "applies_on", "description", "allow_override", "approver"]
EXPECTED_DELIVERABLE = ["name", "description", "required"]
EXPECTED_STEP = ["name", "description", "weight"]
EXPECTED_TRANSITION = ["from", "to", "kind", "label", "requires_reason"]
EXPECTED_FIELD_REF = ["work_type", "key"]


def test_export_structure_order_and_plain_types(s):
    built = build_experiments(s, publish=True)
    data = export_definition(s.conn, built.definition_id)
    assert_plain(data)
    assert list(data) == EXPECTED_ROOT
    assert (data["format"], data["schema_version"]) == (FORMAT_ID, SCHEMA_VERSION)
    assert (data["name"], data["description"]) == ("ניהול ניסויים", "תהליך לדוגמה לניסוי מדעי")
    assert [x["key"] for x in data["stages"]] == list(built.stages)
    for stage in data["stages"]:
        assert list(stage) == EXPECTED_STAGE
        for ref in stage["required_fields"]:
            assert list(ref) == EXPECTED_FIELD_REF
        assert all(list(g) == EXPECTED_GATE for g in stage["gates"])
        assert all(list(d) == EXPECTED_DELIVERABLE for d in stage["deliverables"])
        assert all(list(x) == EXPECTED_STEP for x in stage["steps"])
    assert all(list(x) == EXPECTED_TRANSITION for x in data["transitions"])
    goal = data["stages"][0]
    assert goal["initial"] is True and goal["duration_days"] == 3 and goal["duration_basis"] == "calendar"
    assert goal["required_fields"] == [
        {"work_type": "סוג של ניהול ניסויים", "key": "hypothesis"},
        {"work_type": "סוג של ניהול ניסויים", "key": "objective"},
    ]
    assert data["stages"][2]["optional"] is True and data["stages"][7]["terminal"] is True
    analyze = data["stages"][5]
    assert [x["weight"] for x in analyze["steps"]] == [2.0, 1.0]
    assert len(data["transitions"]) == 7 + 3 + 2 + 2 + 1


def test_export_carries_no_ids_uids_dates_or_paths(s):
    built = build_lifecycle(s, publish=True)
    wd.ensure_draft(s, built.definition_id)  # clones carry lineage uids ("root~2"): they must not leak either
    text = dump_yaml(export_definition(s.conn, built.definition_id))
    data = load_yaml(text)
    known = {*EXPECTED_ROOT, *EXPECTED_STAGE, *EXPECTED_GATE, *EXPECTED_DELIVERABLE, *EXPECTED_STEP,
             *EXPECTED_TRANSITION, *EXPECTED_FIELD_REF}
    seen: set[str] = set()

    def walk(node):
        if isinstance(node, dict):
            seen.update(node)
            for item in node.values():
                walk(item)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(data)
    assert seen <= known, seen - known
    assert "~" not in text and not re.search(r"\b[0-9a-f]{8}-[0-9a-f]{4}-", text)
    assert not re.search(r"\d{4}-\d{2}-\d{2}T", text) and "\\" not in text and "://" not in text


def test_export_version_selection(s):
    built = build_experiments(s, publish=True)
    v1 = built.version_id
    v2 = wd.ensure_draft(s, built.definition_id)
    wd.update_stage(s, stage_by_key(s.conn, v2, "goal"), name="שם בטיוטה")
    default = export_definition(s.conn, built.definition_id)
    assert default["stages"][0]["name"] == "הגדרת מטרת הניסוי"  # latest PUBLISHED, not the draft
    assert export_definition(s.conn, built.definition_id, version_id=v1) == default
    assert export_definition(s.conn, built.definition_id, version_id=v2)["stages"][0]["name"] == "שם בטיוטה"
    wd.publish_draft(s, built.definition_id)
    assert export_definition(s.conn, built.definition_id)["stages"][0]["name"] == "שם בטיוטה"
    assert export_definition(s.conn, built.definition_id, version_id=v1)["stages"][0]["name"] == "הגדרת מטרת הניסוי"
    assert wd.get_version(s.conn, v1).status == "retired"  # retired versions stay exportable


def test_export_of_a_definition_that_has_only_a_draft(s):
    built = build_lifecycle(s)
    exported = export_definition(s.conn, built.definition_id)
    assert exported["name"] == "מחזור חיי פרויקט" and len(exported["stages"]) == 7


def test_export_refusals(s):
    built = build_experiments(s)
    other = build_lifecycle(s)
    refuses("entity_not_found", export_definition, s.conn, 9999)
    refuses("entity_not_found", export_definition, s.conn, built.definition_id, version_id=other.version_id)
    refuses("entity_not_found", export_definition, s.conn, built.definition_id, version_id=9999)
    empty = wd.create_definition(s, "בלי גרסאות")
    wd.discard_draft(s, empty)
    refuses("wf_no_draft", export_definition, s.conn, empty)


def test_export_is_deterministic_and_workspace_independent(s, s2):
    first = build_experiments(s, publish=True)
    second = build_experiments(s2, publish=True)
    assert first.fields != {} and second.fields != {}
    text = dump_yaml(export_definition(s.conn, first.definition_id))
    assert text == dump_yaml(export_definition(s.conn, first.definition_id))
    assert text == dump_yaml(export_definition(s2.conn, second.definition_id))  # ids differ, text does not


def test_required_fields_are_exported_sorted_by_work_type_and_key(s):
    _, zeta = make_work_type(s, "Zeta", ("k2", "k1"))
    _, alpha = make_work_type(s, "alpha", ("k3",))
    _, hebrew = make_work_type(s, "אלף", ("k1",))
    built = build_lifecycle(s)
    for field_id in (hebrew["k1"], zeta["k1"], zeta["k2"], alpha["k3"]):
        wd.add_required_field(s, built.stages["discovery"], field_id)
    refs = export_definition(s.conn, built.definition_id)["stages"][0]["required_fields"]
    assert [(r["work_type"], r["key"]) for r in refs] == [("alpha", "k3"), ("Zeta", "k1"), ("Zeta", "k2"), ("אלף", "k1")]


# ================================================================================================== yaml text layer


def test_dump_keeps_hebrew_readable_and_round_trips_exactly(s):
    for built in (build_experiments(s, publish=True), build_lifecycle(s, publish=True)):
        data = export_definition(s.conn, built.definition_id)
        text = dump_yaml(data)
        assert "ניהול" in text or "מחזור חיי פרויקט" in text  # real characters, not \uXXXX escapes
        assert "\\u05" not in text and "\r" not in text
        assert load_yaml(text) == data
        assert_plain(load_yaml(text))
        assert load_yaml(text.encode("utf-8")) == data
        assert load_yaml("\ufeff" + text) == data and load_yaml(b"\xef\xbb\xbf" + text.encode("utf-8")) == data
        assert load_yaml(text.replace("\n", "\r\n")) == data  # a file edited on Windows


ODD_STRINGS = [
    "yes", "no", "null", "Null", "~", "true", "off", "123", "-1", "1e3", "0x1F", "0o7", ".nan", ".inf", "2020-01-01",
    "2020-01-01 10:00:00", "10:30", "1_000", ":", "- x", "# comment", "a: b", "a #b", "<<", "=", "!tag", "&anchor",
    "*alias", "%x", "@x", "`x", "'", '"', "[", "{", "]", "}", ",", "|", ">", "? x", "line1\nline2", "  leading",
    "trailing  ", "\ttab", "ends\n", "\n\nstarts", "\u2028", "\u2029", "\ufeff", "ש", "שלום עולם", "\u200f", "\u200eab",
    ("מילה " * 80).strip(), "x" * 300, "a" + " " * 40 + "b", "emoji 🙂", "niqqud שָׁלוֹם", "{name}", "%s %(x)s {0}",
]


@pytest.mark.parametrize("value", ODD_STRINGS, ids=[ascii(v)[:30] for v in ODD_STRINGS])
def test_odd_strings_survive_a_dump_load_round_trip(value):
    data = {"k": value, "list": [value, {"inner": value}]}
    back = load_yaml(dump_yaml(data))
    assert back == data and type(back["k"]) is str


def test_dump_refuses_what_yaml_cannot_reproduce_exactly():
    for bad in ("x\x85y", "\ud800"):  # NEL turns into a space, a lone surrogate cannot be parsed back
        err = refuses("invalid_value", dump_yaml, {"k": bad})
        assert "round trip" in err.detail
    for escaped in ("a\x00b", "a\x07b"):  # these are escaped by YAML and read back exactly (the schema refuses them)
        assert load_yaml(dump_yaml({"k": escaped})) == {"k": escaped}


@pytest.mark.parametrize(
    "value",
    [{1, 2}, (1, 2), b"bytes", float("nan"), float("inf"), object(), {1: "x"}, {"a": {None: 1}}, [{"a": {3}}], 1 + 2j,
     datetime.date(2020, 1, 1), range(3)],
    ids=lambda v: type(v).__name__ + (":" + repr(v) if isinstance(v, float) else ""),
)
def test_dump_refuses_non_plain_data(value):
    refuses("invalid_value", dump_yaml, value)
    refuses("invalid_value", dump_yaml, {"k": value})


def test_dump_refuses_text_over_the_size_cap(monkeypatch):
    monkeypatch.setattr(wio, "MAX_BYTES", 2000)
    refuses("wf_import_too_large", dump_yaml, {"k": "x" * 3000})
    assert dump_yaml({"k": "x" * 1000})


def test_load_returns_plain_types():
    data = load_yaml("a: [1, 2.5, 'x', true, null, {b: c}]\nd: 0x1F\ne: -3\nf: 1_000\n")
    assert data == {"a": [1, 2.5, "x", True, None, {"b": "c"}], "d": 31, "e": -3, "f": 1000}
    assert_plain(data)
    assert load_yaml("- 1\n- 2") == [1, 2] and load_yaml("5") == 5 and load_yaml("---\n") is None


def test_yaml_one_one_booleans_are_the_reason_exports_quote_strings():
    assert load_yaml("a: yes") == {"a": True}  # an unquoted "yes" is a boolean...
    assert "'yes'" in dump_yaml({"a": "yes"}) or '"yes"' in dump_yaml({"a": "yes"})  # ...so a string "yes" is quoted
    invalid(mutated(("name",), load_yaml("n: no")["n"]), "wf_import_schema", "bad_type", "name")


def test_size_cap_boundaries(monkeypatch):
    monkeypatch.setattr(wio, "MAX_BYTES", 1000)  # the logic is the same at any size; 2 MB documents parse slowly
    at_cap = "k: " + "x" * 997
    assert len(at_cap.encode("utf-8")) == 1000
    assert load_yaml(at_cap) == {"k": "x" * 997} and load_yaml(at_cap.encode("utf-8")) == {"k": "x" * 997}
    for over in (at_cap + "x", (at_cap + "x").encode("utf-8")):
        with pytest.raises(WorkflowImportError) as err:
            load_yaml(over)
        assert (err.value.code, err.value.reason_code) == ("wf_import_too_large", "size")
    hebrew = "k: " + "ש" * 498  # 3 + 996 bytes: fewer characters than the cap, and bytes are what count
    assert len(hebrew) < 1000 and len(hebrew.encode("utf-8")) == 999
    assert load_yaml(hebrew)
    for over in ("k: " + "ש" * 499, "ש" * 501):
        with pytest.raises(WorkflowImportError) as err:
            load_yaml(over)
        assert err.value.code == "wf_import_too_large", len(over)


def test_the_real_caps_and_the_refusal_of_one_byte_too_many():
    assert MAX_BYTES == 2 * 1024 * 1024
    for over in ("a" * (MAX_BYTES + 1), b"a" * (MAX_BYTES + 1), "ש" * (MAX_BYTES // 2 + 1), ("ש" * (MAX_BYTES // 2 + 1)).encode("utf-8")):
        with pytest.raises(WorkflowImportError) as err:
            load_yaml(over)
        assert (err.value.code, err.value.reason_code) == ("wf_import_too_large", "size")
    assert HEBREW.search(err.value.user_message()) and "2" in err.value.user_message()


def test_a_document_of_exactly_the_maximum_size_loads():
    at_cap = "k: " + "x" * (MAX_BYTES - 3)
    assert len(at_cap.encode("utf-8")) == MAX_BYTES
    assert len(load_yaml(at_cap)["k"]) == MAX_BYTES - 3


# (text, code, reason, path or None)
MALICIOUS = [
    ("!!python/object/apply:os.system ['echo hi']", "wf_import_unsafe", "tag", "$"),
    ("a: !!python/object/new:subprocess.Popen [[calc]]", "wf_import_unsafe", "tag", "a"),
    ("a: !!python/name:os.system", "wf_import_unsafe", "tag", "a"),
    ("a: !!python/module:os", "wf_import_unsafe", "tag", "a"),
    ("a: !!python/object:builtins.object {}", "wf_import_unsafe", "tag", "a"),
    ("- !!python/tuple [1, 2]", "wf_import_unsafe", "tag", "$[0]"),
    ("a: !!binary aGVsbG8=", "wf_import_unsafe", "tag", "a"),
    ("a: !!set {x: null}", "wf_import_unsafe", "tag", "a"),
    ("a: !!omap [x: 1]", "wf_import_unsafe", "tag", "a"),
    ("a: !!pairs [x: 1]", "wf_import_unsafe", "tag", "a"),
    ("a: !!timestamp 2020-01-01", "wf_import_unsafe", "tag", "a"),
    ("a: !custom value", "wf_import_unsafe", "tag", "a"),
    ("a: !!str 5", "wf_import_unsafe", "tag", "a"),  # even harmless explicit tags: there is no reason to allow any
    ("a: !!int '5'", "wf_import_unsafe", "tag", "a"),
    ("a: !<tag:yaml.org,2002:python/object/apply:os.system> [x]", "wf_import_unsafe", "tag", "a"),
    ("a: &x 1\nb: *x", "wf_import_unsafe", "alias", "a"),
    ("a: &x [1]", "wf_import_unsafe", "alias", "a"),
    ("a: *undefined", "wf_import_unsafe", "alias", "a"),
    ("<<: {a: 1}", "wf_import_unsafe", "alias", "<<"),
    ("base: &b {a: 1}\nd:\n  <<: *b", "wf_import_unsafe", "alias", "base"),
    ("? [1, 2]\n: x", "wf_import_unsafe", "complex_key", None),
    ("? {a: 1}\n: x", "wf_import_unsafe", "complex_key", None),
    ("1: x", "wf_import_unsafe", "complex_key", "$"),
    ("null: x", "wf_import_unsafe", "complex_key", "$"),
    ("true: x", "wf_import_unsafe", "complex_key", "$"),
    ("1.5: x", "wf_import_unsafe", "complex_key", "$"),
    ("2020-01-01: x", "wf_import_unsafe", "complex_key", "$"),
    ("a: 2020-01-01", "wf_import_unsafe", "scalar", "a"),
    ("a: 2020-01-01 10:00:00", "wf_import_unsafe", "scalar", "a"),
    ("a: .nan", "wf_import_unsafe", "scalar", "a"),
    ("a: .inf", "wf_import_unsafe", "scalar", "a"),
    ("a: -.inf", "wf_import_unsafe", "scalar", "a"),
    ("l:\n  - 1\n  - .NaN", "wf_import_unsafe", "scalar", "l[1]"),
    ("a: 2020-13-45", "wf_import_unreadable", "syntax", None),
    ("a: 1\na: 2", "wf_import_schema", "duplicate_key", "a"),
    ("a: 1\n\"a\": 2", "wf_import_schema", "duplicate_key", "a"),
    ("x:\n  y: 1\n  y: 2", "wf_import_schema", "duplicate_key", "x.y"),
    ("l:\n  - k: 1\n    k: 2", "wf_import_schema", "duplicate_key", "l[0].k"),
    ("a: 1\n---\nb: 2", "wf_import_unreadable", "multiple_documents", None),
    ("---\na: 1\n---\nb: 2", "wf_import_unreadable", "multiple_documents", None),
    ("a: 1\n---\n", "wf_import_unreadable", "multiple_documents", None),
    ("a: 1\n...\n---\nb: 2", "wf_import_unreadable", "multiple_documents", None),
    ("", "wf_import_unreadable", "empty_document", None),
    ("   ", "wf_import_unreadable", "empty_document", None),
    ("\n\n", "wf_import_unreadable", "empty_document", None),
    ("# only a comment", "wf_import_unreadable", "empty_document", None),
    ("a: [1, 2", "wf_import_unreadable", "syntax", None),
    ("a: b: c", "wf_import_unreadable", "syntax", None),
    ("a:\n\tb: 1", "wf_import_unreadable", "syntax", None),
    ("{", "wf_import_unreadable", "syntax", None),
    ("a: 'unterminated", "wf_import_unreadable", "syntax", None),
    ("- a\nb: 1", "wf_import_unreadable", "syntax", None),
    ("a: x\x00y", "wf_import_unreadable", "syntax", None),
    ("a: \x07", "wf_import_unreadable", "syntax", None),
    ('a: "\\ud800"', "wf_import_unreadable", "syntax", None),
    ("[" * 11 + "]" * 11, "wf_import_too_complex", "depth", None),
    ("{a: " * 11 + "1" + "}" * 11, "wf_import_too_complex", "depth", None),
    ("[" * 100_000, "wf_import_too_complex", "depth", None),
    ("a:\n" + "".join("  " * i + f"k{i}:\n" for i in range(1, 12)) + "  " * 12 + "x: 1", "wf_import_too_complex", "depth", None),
]


@pytest.mark.parametrize(
    ("text", "code", "reason", "path"), MALICIOUS, ids=[f"{i:02d}-{r}-{ascii(x)[:24]}" for i, (x, _c, r, _p) in enumerate(MALICIOUS)]
)
def test_malicious_or_broken_yaml_is_refused_before_anything_is_built(text, code, reason, path):
    for source in (text, text.encode("utf-8")):
        with pytest.raises(WorkflowImportError) as err:
            load_yaml(source)
        assert (err.value.code, err.value.reason_code) == (code, reason), err.value.path
        if path is not None:
            assert err.value.path == path
        assert HEBREW.search(err.value.user_message())


def test_nesting_depth_is_capped_at_ten_levels():
    assert MAX_DEPTH == 10
    assert load_yaml("[" * 10 + "]" * 10) == [[[[[[[[[[]]]]]]]]]]
    with pytest.raises(WorkflowImportError) as err:
        load_yaml("[" * 11 + "]" * 11)
    assert err.value.reason_code == "depth"


def test_node_count_boundaries(monkeypatch):
    monkeypatch.setattr(wio, "MAX_NODES", 50)
    at_cap = "[" + ",".join(["1"] * 49) + "]"  # the list itself plus 49 items
    assert len(load_yaml(at_cap)) == 49
    with pytest.raises(WorkflowImportError) as err:
        load_yaml("[" + ",".join(["1"] * 50) + "]")
    assert (err.value.code, err.value.reason_code) == ("wf_import_too_complex", "nodes")
    with pytest.raises(WorkflowImportError) as err:  # mapping keys and values count too
        load_yaml("{" + ",".join(f"k{i}: 1" for i in range(25)) + "}")
    assert err.value.reason_code == "nodes"
    assert len(load_yaml("{" + ",".join(f"k{i}: 1" for i in range(24)) + "}")) == 24


def test_the_real_node_cap_refuses_a_quarter_of_a_million_items():
    assert MAX_NODES == 250_000
    with pytest.raises(WorkflowImportError) as err:
        load_yaml("[" + ",".join(["1"] * MAX_NODES) + "]")  # refused while scanning, nothing is built
    assert (err.value.code, err.value.reason_code) == ("wf_import_too_complex", "nodes")


def test_alias_bombs_are_refused_instantly_without_expansion():
    lines = ['a: &a ["lol","lol","lol","lol","lol","lol","lol","lol","lol"]']
    previous = "a"
    for name in "bcdefghi":
        lines.append(f"{name}: &{name} [" + ",".join(f"*{previous}" for _ in range(9)) + "]")
        previous = name
    bomb = "\n".join(lines)
    started = time.monotonic()
    with pytest.raises(WorkflowImportError) as err:
        load_yaml(bomb)
    assert (err.value.code, err.value.reason_code) == ("wf_import_unsafe", "alias")
    assert time.monotonic() - started < 2.0


def test_python_tags_never_execute(tmp_path):
    marker = tmp_path / "pwned"
    for payload in (
        f"!!python/object/apply:os.mkdir ['{marker.as_posix()}']",
        f"a: !!python/object/apply:os.mkdir ['{marker.as_posix()}']",
        f"- !!python/object/apply:pathlib.Path.mkdir [!!python/object/apply:pathlib.Path ['{marker.as_posix()}']]",
        f"!!python/object/new:os.mkdir ['{marker.as_posix()}']",
    ):
        with pytest.raises(WorkflowImportError):
            load_yaml(payload)
        with pytest.raises(WorkflowImportError):
            validate_template(payload)  # not even a parsed value: text is not a template
    assert not marker.exists()


def test_input_that_is_not_text_is_unreadable():
    for source in (b"\xff\xfea\x00", "a: 1".encode("utf-16"), b"a: \xc3\x28", "a: \ud800", 5, None, ["a"]):
        with pytest.raises(WorkflowImportError) as err:
            load_yaml(source)
        assert err.value.code == "wf_import_unreadable" and err.value.reason_code in ("encoding", "syntax")


def test_quoted_escapes_load_as_plain_text_and_are_refused_by_the_schema():
    # YAML escapes can smuggle control characters past the text scan: the schema must refuse them
    data = load_yaml('name: "a\\x00b"')
    assert data == {"name": "a\x00b"}
    for escape, reason in (("\\x00", "control"), ("\\x07", "control"), ("\\x7f", "control"), ("\\u202e", "bidi"), ("\\u2067", "bidi")):
        loaded = load_yaml(f'format: {FORMAT_ID}\nschema_version: 1\nname: "a{escape}b"\nstages: []\n')
        invalid(loaded, "wf_import_unsafe", reason, "name", note=escape)


def test_a_template_that_is_not_a_mapping_is_refused_by_the_schema():
    for text in ("5", "- a\n- b", "x", "---\n", "null"):
        invalid(load_yaml(text), "wf_import_schema", "not_mapping", "$", note=text)


# ---------------------------------------------------------------------------------------------- files


def test_template_files_round_trip_and_leave_no_temporary_file(tmp_path, s):
    data = export_definition(s.conn, build_experiments(s, publish=True).definition_id)
    out = tmp_path / "out"
    out.mkdir()
    target = out / "תבנית ניסויים #1 & 2.yaml"
    write_template_file(target, data)
    assert read_template_file(target) == data
    raw = target.read_bytes()
    assert raw.decode("utf-8") == dump_yaml(data) and b"\r\n" not in raw and not raw.startswith(b"\xef\xbb\xbf")
    write_template_file(target, {**data, "name": "אחר"})  # replaces atomically
    assert read_template_file(target)["name"] == "אחר"
    assert sorted(p.name for p in out.iterdir()) == [target.name]


def test_template_file_failures_are_clean_and_keep_the_old_file(tmp_path, monkeypatch):
    out = tmp_path / "out"
    out.mkdir()
    target = out / "t.yaml"
    write_template_file(target, {"format": FORMAT_ID})
    original = target.read_bytes()
    refuses("invalid_value", write_template_file, target, {"a": {1, 2}})
    assert target.read_bytes() == original
    with pytest.raises(RMError) as err:
        write_template_file(out / "missing folder" / "t.yaml", {"a": 1})
    assert err.value.code == "not_found" and HEBREW.search(err.value.user_message())
    (out / "folder").mkdir()
    with pytest.raises(RMError) as err:
        write_template_file(out / "folder", {"a": 1})  # the target is a folder
    assert err.value.code in ("access_denied", "io")

    def failing_replace(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", failing_replace)
    with pytest.raises(RMError) as err:
        write_template_file(target, {"a": 2})
    assert err.value.code == "io"
    monkeypatch.undo()
    assert target.read_bytes() == original
    assert sorted(p.name for p in out.iterdir()) == ["folder", "t.yaml"]  # no .partial file left behind


def test_reading_template_files(tmp_path, monkeypatch):
    monkeypatch.setattr(wio, "MAX_BYTES", 1000)
    with pytest.raises(RMError) as err:
        read_template_file(tmp_path / "nope.yaml")
    assert err.value.code == "not_found"
    with pytest.raises(RMError):
        read_template_file(tmp_path)  # a folder
    big = tmp_path / "big.yaml"
    big.write_bytes(b"k: " + b"x" * 998)  # one byte over
    with pytest.raises(WorkflowImportError) as err:
        read_template_file(big)
    assert err.value.code == "wf_import_too_large"
    exact = tmp_path / "exact.yaml"
    exact.write_bytes(b"k: " + b"x" * 997)
    assert len(read_template_file(exact)["k"]) == 997
    broken = tmp_path / "broken.yaml"
    broken.write_bytes(b"a: !!python/object/apply:os.system ['x']")
    with pytest.raises(WorkflowImportError) as err:
        read_template_file(broken)
    assert err.value.reason_code == "tag"
    utf16 = tmp_path / "utf16.yaml"
    utf16.write_bytes("a: 1".encode("utf-16"))
    with pytest.raises(WorkflowImportError) as err:
        read_template_file(utf16)
    assert err.value.reason_code == "encoding"


def test_oversized_file_is_read_only_up_to_the_cap(tmp_path, monkeypatch):
    monkeypatch.setattr(wio, "MAX_BYTES", 1000)
    big = tmp_path / "huge.yaml"
    big.write_bytes(b"k: " + b"x" * 5000)
    asked: list[int | None] = []
    real_open = open

    class Spy:
        def __init__(self, handle):
            self.handle = handle

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self.handle.close()

        def read(self, size=-1):
            asked.append(size)
            return self.handle.read(size)

    monkeypatch.setattr(wio, "open", lambda *a, **k: Spy(real_open(*a, **k)), raising=False)
    with pytest.raises(WorkflowImportError):
        read_template_file(big)
    assert asked == [1001]  # one byte past the cap is enough to know; never the whole file


# ================================================================================================== strict schema


def case(path: tuple, value: object, code: str, reason: str, where: str | None = None):
    label = f"{dotted(path)}:{reason}:{'DROP' if value is DROP else ascii(value)[:24]}"
    return pytest.param(path, value, code, reason, where if where is not None else dotted(path), id=label)


SCHEMA, UNSAFE = "wf_import_schema", "wf_import_unsafe"
RICH = ("stages", 1)  # the stage that has gates, deliverables, steps and required fields


def stage_cases() -> list:
    out = []
    key = ("stages", 0, "key")
    out += [case(key, DROP, SCHEMA, "missing_key"), case(("stages", 0, "name"), DROP, SCHEMA, "missing_key")]
    out += [case(key, bad, SCHEMA, "bad_format") for bad in ("", "a", "A1", "1ab", "a-b", "a b", "x" * 65, "é", "_a", "a\n", "AB")]
    out += [case(key, bad, SCHEMA, "bad_type") for bad in (5, None, ["a"], True, 1.5)]
    name = ("stages", 0, "name")
    out += [case(name, None, SCHEMA, "bad_type"), case(name, 5, SCHEMA, "bad_type"), case(name, "", SCHEMA, "empty"),
            case(name, "  \u00a0 ", SCHEMA, "empty"), case(name, "x" * 201, SCHEMA, "too_long")]
    for flag in ("optional", "initial", "terminal", "require_steps_done"):
        out += [case(("stages", 0, flag), bad, SCHEMA, "bad_type") for bad in ("yes", "true", 1, 0, [], {}, 1.0)]
    days = ("stages", 0, "duration_days")
    out += [case(days, bad, SCHEMA, "bad_value") for bad in (-1, wd.MAX_DURATION_DAYS + 1, 10**9)]
    out += [case(days, bad, SCHEMA, "bad_type") for bad in ("5", 5.0, True, [], {})]
    basis = ("stages", 0, "duration_basis")
    out += [case(basis, "weekly", SCHEMA, "bad_value"), case(basis, "", SCHEMA, "bad_value"),
            case(basis, 5, SCHEMA, "bad_type"), case(basis, None, SCHEMA, "bad_type")]
    color = ("stages", 0, "color")
    out += [case(color, bad, SCHEMA, "bad_format") for bad in ("red", "#12345", "#GGGGGG", "123456", "#1234567", "", "#12 456")]
    out += [case(color, bad, SCHEMA, "bad_type") for bad in (5, ["#000000"], True)]
    for field in ("owner", "reviewer"):
        path = ("stages", 0, field)
        out += [case(path, "x" * 201, SCHEMA, "too_long"), case(path, 5, SCHEMA, "bad_type"),
                case(path, "a\tb", UNSAFE, "control")]
    for field in ("description", "entry_criteria", "exit_criteria"):
        path = ("stages", 0, field)
        out += [case(path, "x" * 5001, SCHEMA, "too_long"), case(path, 5, SCHEMA, "bad_type"), case(path, ["a"], SCHEMA, "bad_type")]
    return out


def nested_cases() -> list:
    out = []
    refs = (*RICH, "required_fields")
    ref = (*refs, 0)
    out += [case(refs, bad, SCHEMA, "not_list") for bad in ("x", {}, 5, True)]
    out += [case(ref, bad, SCHEMA, "not_mapping") for bad in (5, "x", None, ["a"])]
    out += [case((*ref, "work_type"), DROP, SCHEMA, "missing_key"), case((*ref, "key"), DROP, SCHEMA, "missing_key")]
    out += [case((*ref, "key"), bad, SCHEMA, "bad_format") for bad in ("A", "", "a", "a-b", "1a", "x" * 65, "é")]
    out += [case((*ref, "key"), bad, SCHEMA, "bad_type") for bad in (5, None, ["a"])]
    out += [case((*ref, "work_type"), "", SCHEMA, "empty"), case((*ref, "work_type"), None, SCHEMA, "bad_type"),
            case((*ref, "work_type"), 5, SCHEMA, "bad_type"), case((*ref, "work_type"), "x" * 201, SCHEMA, "too_long")]
    gates = (*RICH, "gates")
    gate = (*gates, 0)
    out += [case(gates, bad, SCHEMA, "not_list") for bad in ("x", {}, 5)]
    out += [case(gate, bad, SCHEMA, "not_mapping") for bad in (5, "x", None)]
    out += [case((*gate, "name"), DROP, SCHEMA, "missing_key"), case((*gate, "kind"), DROP, SCHEMA, "missing_key")]
    out += [case((*gate, "name"), bad, SCHEMA, reason) for bad, reason in (("", "empty"), (None, "bad_type"), (5, "bad_type"), ("x" * 201, "too_long"))]
    out += [case((*gate, "kind"), bad, SCHEMA, "bad_value") for bad in ("magic", "", "APPROVAL")]
    out += [case((*gate, "kind"), bad, SCHEMA, "bad_type") for bad in (5, None, ["approval"])]
    out += [case((*gate, "applies_on"), bad, SCHEMA, "bad_value") for bad in ("never", "", "EXIT")]
    out += [case((*gate, "applies_on"), bad, SCHEMA, "bad_type") for bad in (5, None, ["exit"])]
    out += [case((*gate, "allow_override"), bad, SCHEMA, "bad_type") for bad in ("x", 1, [])]
    out += [case((*gate, "approver"), "x" * 201, SCHEMA, "too_long"), case((*gate, "description"), "x" * 5001, SCHEMA, "too_long")]
    deliverables = (*RICH, "deliverables")
    item = (*deliverables, 0)
    out += [case(deliverables, "x", SCHEMA, "not_list"), case(item, 5, SCHEMA, "not_mapping"),
            case((*item, "name"), DROP, SCHEMA, "missing_key"), case((*item, "name"), "", SCHEMA, "empty"),
            case((*item, "required"), "x", SCHEMA, "bad_type"), case((*item, "required"), 1, SCHEMA, "bad_type"),
            case((*item, "description"), "x" * 5001, SCHEMA, "too_long")]
    steps = (*RICH, "steps")
    step = (*steps, 0)
    out += [case(steps, {}, SCHEMA, "not_list"), case(step, 5, SCHEMA, "not_mapping"),
            case((*step, "name"), DROP, SCHEMA, "missing_key"), case((*step, "name"), None, SCHEMA, "bad_type")]
    out += [case((*step, "weight"), bad, SCHEMA, "bad_value") for bad in (0, -1, 0.0, -0.5, float("nan"), float("inf"))]
    out += [case((*step, "weight"), bad, SCHEMA, "bad_type") for bad in ("2", True, [], {})]
    return out


def transition_cases() -> list:
    out = []
    first = ("transitions", 0)
    out += [case(("transitions",), bad, SCHEMA, "not_list") for bad in ("x", {}, 5, True)]
    out += [case(first, bad, SCHEMA, "not_mapping") for bad in (5, "x", None, ["a"])]
    for end in ("from", "to", "kind"):
        out.append(case((*first, end), DROP, SCHEMA, "missing_key"))
    for end in ("from", "to"):
        out += [case((*first, end), "nope", SCHEMA, "unknown_stage"), case((*first, end), "ab", SCHEMA, "unknown_stage")]
        out += [case((*first, end), bad, SCHEMA, "bad_format") for bad in ("A", "", "a-b", "x" * 65)]
        out += [case((*first, end), bad, SCHEMA, "bad_type") for bad in (5, None, ["start"])]
    out += [case((*first, "kind"), bad, SCHEMA, "bad_value") for bad in ("teleport", "", "ADVANCE")]
    out += [case((*first, "kind"), bad, SCHEMA, "bad_type") for bad in (5, None, ["advance"])]
    out += [case((*first, "label"), "x" * 201, SCHEMA, "too_long"), case((*first, "label"), 5, SCHEMA, "bad_type"),
            case((*first, "label"), "a\nb", UNSAFE, "control")]
    out += [case((*first, "requires_reason"), bad, SCHEMA, "bad_type") for bad in ("x", 1, [])]
    return out


def root_cases() -> list:
    out = [case(("format",), bad, SCHEMA, "wrong_format") for bad in ("other.format", "", None, 5, "RESEARCHMANAGER.WORKFLOW")]
    out += [case(("format",), DROP, SCHEMA, "missing_key"), case(("schema_version",), DROP, SCHEMA, "missing_key")]
    out += [case(("schema_version",), bad, SCHEMA, "bad_value") for bad in (0, -1, "1", 1.0, True, None, [1])]
    out += [case(("name",), DROP, SCHEMA, "missing_key"), case(("stages",), DROP, SCHEMA, "missing_key")]
    out += [case(("name",), bad, SCHEMA, "bad_type") for bad in (None, 5, ["x"], True)]
    out += [case(("name",), "", SCHEMA, "empty"), case(("name",), " \u00a0 ", SCHEMA, "empty"),
            case(("name",), "x" * 201, SCHEMA, "too_long")]
    out += [case(("description",), bad, SCHEMA, "bad_type") for bad in (5, ["x"], True)]
    out += [case(("description",), "x" * 5001, SCHEMA, "too_long")]
    out += [case(("stages",), bad, SCHEMA, "not_list") for bad in ("x", {}, None, 5)]
    out += [case(("stages", 0), bad, SCHEMA, "not_mapping") for bad in ("x", None, ["a"], 5)]
    out += [case((extra,), 1, SCHEMA, "unknown_key") for extra in
            ("extra", "builtin", "is_builtin", "status", "version", "published", "id", "uid", "Name", "stage")]
    for prefix in (("stages", 0), (*RICH, "gates", 0), (*RICH, "deliverables", 0), (*RICH, "steps", 0),
                   (*RICH, "required_fields", 0), ("transitions", 0)):
        out += [case((*prefix, extra), 1, SCHEMA, "unknown_key") for extra in ("extra", "id", "uid", "Key", "is_initial")]
    return out


CASES = [*root_cases(), *stage_cases(), *nested_cases(), *transition_cases()]


@pytest.mark.parametrize(("path", "value", "code", "reason", "where"), CASES)
def test_schema_refuses(path, value, code, reason, where):
    e = invalid(mutated(path, value), code, reason, where)
    message = e.user_message()
    assert HEBREW.search(message) and "{" not in message and where in message


def test_every_refusal_is_also_refused_by_import_and_writes_nothing(s):
    before = row_counts(s.conn)
    for param in CASES:
        path, value, code, reason, where = param.values
        data = mutated(path, value)
        with pytest.raises(WorkflowImportError) as err:
            import_definition(s, data)
        assert (err.value.code, err.value.reason_code, err.value.path) == (code, reason, where), param.id
    assert row_counts(s.conn) == before and not wd.list_definitions(s.conn, include_archived=True)


def test_limits_are_enforced_before_the_content_is_read():
    for key, path, limit in (("stages", ("stages",), 100), ("transitions", ("transitions",), 500),
                             ("gates", (*RICH, "gates"), 20), ("deliverables", (*RICH, "deliverables"), 40),
                             ("step_templates", (*RICH, "steps"), 60), ("required_fields", (*RICH, "required_fields"), 40)):
        assert wd.LIMITS[key] == limit
        invalid(mutated(path, [{}] * (limit + 1)), SCHEMA, "too_many", dotted(path), note=key)  # junk items: never inspected
    ok_fields = [{"work_type": WORK_TYPE, "key": f"k{i:02d}"} for i in range(40)]
    assert validate_template(mutated((*RICH, "required_fields"), ok_fields)).name == "תבנית בדיקה"
    ok_gates = [{"name": f"שער {i}", "kind": "approval"} for i in range(20)]
    assert validate_template(mutated((*RICH, "gates"), ok_gates)).gate_count == 20


def test_structural_rules_between_elements():
    data = template()
    data["stages"][2]["key"] = "work"
    invalid(data, SCHEMA, "duplicate_stage_key", "stages[2].key")
    data = template()
    data["stages"][2]["initial"] = True
    invalid(data, SCHEMA, "multiple_initial", "stages")
    for end in ("from", "to"):
        data = template()
        data["transitions"][1][end] = "ghost"
        invalid(data, SCHEMA, "unknown_stage", f"transitions[1].{end}")
    data = template()
    data["transitions"] = [{"from": "work", "to": "work", "kind": "advance"}]
    invalid(data, SCHEMA, "self_transition", "transitions[0]")
    for kind in ("skip", "branch", "reopen"):
        data["transitions"] = [{"from": "work", "to": "work", "kind": kind}]
        invalid(data, SCHEMA, "self_transition", "transitions[0]", note=kind)
    data["transitions"] = [{"from": "work", "to": "work", "kind": "rework"}]
    assert validate_template(data)  # a rework loop on the same stage is legitimate
    data = template()
    data["transitions"] = [data["transitions"][1], data["transitions"][1]]
    invalid(data, SCHEMA, "duplicate_transition", "transitions[1]")
    data["transitions"] = [{"from": "work", "to": "done", "kind": "advance"}, {"from": "work", "to": "done", "kind": "skip"}]
    assert validate_template(data)  # same pair, different kind: allowed


def test_schema_version_gate():
    for newer in (2, 3, 99):
        e = invalid(mutated(("schema_version",), newer), "wf_import_version", "bad_value", "schema_version")
        assert e.params["found"] == newer and e.params["supported"] == SCHEMA_VERSION
        assert str(newer) in e.user_message() and HEBREW.search(e.user_message())
    assert validate_template(mutated(("schema_version",), 1))


def test_validation_does_not_modify_its_input_and_is_repeatable():
    data = template()
    snapshot = copy.deepcopy(data)
    first = validate_template(data)
    assert data == snapshot and validate_template(data) == first


def test_optional_keys_may_be_omitted_or_null():
    minimal = {"format": FORMAT_ID, "schema_version": 1, "name": "מינימלי",
               "stages": [{"key": "ab", "name": "יחיד", "terminal": True}]}
    assert validate_template(minimal).stage_names == ("יחיד",)
    nulls = copy.deepcopy(minimal)
    nulls.update(description=None, transitions=None)
    nulls["stages"][0].update(
        description=None, optional=None, initial=None, terminal=None, duration_days=None, owner=None, reviewer=None,
        entry_criteria=None, exit_criteria=None, require_steps_done=None, color=None, required_fields=None,
        gates=None, deliverables=None, steps=None,
    )
    assert validate_template(nulls).stage_names == ("יחיד",)
    assert validate_template({**minimal, "stages": []}).stage_names == ()  # emptiness is a publish-time problem


def test_template_summary_counts():
    summary = validate_template(template())
    assert summary.name == "תבנית בדיקה" and summary.description == "תיאור\nבשתי שורות"
    assert summary.stage_names == ("התחלה", "עבודה", "סיום")
    assert (summary.transition_count, summary.gate_count, summary.deliverable_count, summary.step_count) == (4, 1, 1, 1)
    with pytest.raises(dataclasses.FrozenInstanceError):
        summary.name = "x"  # type: ignore[misc]


# ---------------------------------------------------------------------------------------------- strings

STRING_FIELDS = [
    (("name",), False), (("description",), True),
    (("stages", 0, "name"), False), (("stages", 0, "description"), True), (("stages", 0, "owner"), False),
    (("stages", 1, "reviewer"), False), (("stages", 1, "entry_criteria"), True), (("stages", 1, "exit_criteria"), True),
    (("stages", 1, "required_fields", 0, "work_type"), False),
    (("stages", 1, "gates", 0, "name"), False), (("stages", 1, "gates", 0, "description"), True),
    (("stages", 1, "gates", 0, "approver"), False),
    (("stages", 1, "deliverables", 0, "name"), False), (("stages", 1, "deliverables", 0, "description"), True),
    (("stages", 1, "steps", 0, "name"), False), (("stages", 1, "steps", 0, "description"), True),
    (("transitions", 0, "label"), False),
]
FIELD_IDS = [dotted(p) + (":multi" if m else "") for p, m in STRING_FIELDS]

CONTROL = ["a\x07b", "a\x00b", "a\x7fb", "a\x85b", "a\x1bb", "\x08", "a\u0080b"]
BIDI = ["\u202eאב", "a\u202ab", "a\u202bb", "a\u202cb", "a\u202db", "\u2066x", "\u2067x", "\u2068x", "a\u2069"]
PATHLIKE = [
    "C:\\Users\\x\\f.txt", "c:/x", "d:\\", "\\\\server\\share", "\\\\?\\C:\\x", "http://evil.example/x", "https://x.y", "ftp://x",
    "file:///etc/passwd", "../../secret", "..\\x", "x/../y", "a\\..\\b", "/etc/passwd/", "/usr/bin/", "see C:\\x", "(C:/x)",
    "x=C:\\y", "\"C:\\y\"", "javascript:alert(1)", "data:text/html,x", "vbscript:x", "FILE:x", "see\nC:\\x", "טקסט http://x.y/z",
    # found by the independent review: slash UNC, paths glued to Hebrew words, and texts the builder used to accept
    "//server/share/x", "קובץ:C:\\secret\\x", "שלבC:\\x", "ראו https://wiki.example.org/protocol", "הנתיב C:\\Data\\raw",
    "יחס A:/B", "file:///protocols/p1.pdf", "../shared/template", "\\\\labserver\\protocols", "קובץhttp://x.y", "see //srv/x",
    "ｃ：＼ｘ", "ｈｔｔｐ：／／x.y", "／／server／share",  # full-width look-alikes of the separators
    "  /etc/passwd/", "  file:x",  # the rule is applied to the trimmed text, like the builder does
    "שורה\n/etc/passwd/", "שורה\nfile:x", "שורה\n..\\x",  # every line of a long text is judged on its own
]
HARMLESS = [
    "יחס 3:1", "בין 10:30 ל-11:00", "A/B", "מה/מי", "10 / 20", "v1.2.3", "a:b", "http", "1/2/3", "C:", "פרק 3: מבוא", ".. y",
    "...", "שלום; עולם", "100%", "x@y", "'; DROP TABLE stage_def; --", "<script>alert(1)</script>", "{name} %s ${HOME}",
    "\u200fמימין\u200e", "emoji 🙂", "שָׁלוֹם", "ימין\u200fלשמאל", "וּ", "a" * 10,
    "ו//או", "// הערה", "abcC:\\x", "ref1:/x", "יחס 1:/2", "a/b/c", "x:y:z",
]


@pytest.mark.parametrize(("path", "multiline"), STRING_FIELDS, ids=FIELD_IDS)
def test_text_fields_refuse_control_bidi_and_surrogate_characters(path, multiline):
    for bad in CONTROL:
        invalid(mutated(path, bad), UNSAFE, "control", dotted(path), note=bad)
    for bad in BIDI:
        invalid(mutated(path, bad), UNSAFE, "bidi", dotted(path), note=bad)
    invalid(mutated(path, "a\ud800b"), UNSAFE, "surrogate", dotted(path), note="surrogate")
    if not multiline:
        for bad in ("a\nb", "a\tb", "a\rb"):
            invalid(mutated(path, bad), UNSAFE, "control", dotted(path), note=bad)
    else:
        assert validate_template(mutated(path, "שורה א\n\tשורה ב"))  # newlines and tabs are fine in long texts
        invalid(mutated(path, "a\rb"), UNSAFE, "control", dotted(path), note="CR")


@pytest.mark.parametrize(("path", "multiline"), STRING_FIELDS, ids=FIELD_IDS)
def test_text_fields_refuse_paths_and_urls_but_accept_ordinary_text(path, multiline):
    for bad in PATHLIKE:
        if not multiline and "\n" in bad:
            continue  # a newline is refused earlier, as a control character
        invalid(mutated(path, bad), UNSAFE, "path", dotted(path), note=bad)
    for fine in HARMLESS:
        assert validate_template(mutated(path, fine)), fine


def test_text_in_templates_is_trimmed_not_rejected():
    assert validate_template(mutated(("name",), "   רווחים   ")).name == "רווחים"
    summary = validate_template(mutated(("description",), "  \n  "))
    assert summary.description is None  # blank optional text means "none"


# ================================================================================================== import


def imported(s, data: dict | None = None, **kwargs) -> ImportResult:
    return import_definition(s, data if data is not None else template(), **kwargs)


def test_import_creates_a_new_unpublished_draft_with_everything_in_it(s):
    _wt, fields = make_work_type(s, WORK_TYPE, ("fk",))
    result = imported(s)
    assert isinstance(result, ImportResult) and result.name == "תבנית בדיקה" and not result.renamed
    assert result.missing_fields == ()
    info = wd.get_definition(s.conn, result.definition_id)
    assert (info.name, info.description, info.is_builtin, info.archived) == ("תבנית בדיקה", "תיאור\nבשתי שורות", False, False)
    assert info.published_version_id is None and info.draft_version_id == result.version_id and info.version_count == 1
    version = wd.get_version(s.conn, result.version_id)
    assert (version.version_no, version.status, version.based_on_version_id) == (1, "draft", None)
    d = describe(s.conn, result.version_id)
    assert [st.stage_key for st in d.stages] == ["start", "work", "done"] and [st.position for st in d.stages] == [1, 2, 3]
    start, work, done = d.stages
    assert (start.is_initial, start.duration_days, start.owner_label, start.color) == (True, 2, "אחראי", "#a1b2c3")
    assert (done.is_terminal, done.is_initial, done.is_optional) == (True, False, False)
    assert (work.description, work.duration_basis, work.reviewer_label, work.entry_criteria, work.exit_criteria) == (
        "עבודה שוטפת", "workdays", "בודק", "תנאי כניסה", "תנאי יציאה")
    assert work.require_steps_done and start.duration_basis == "calendar"
    assert [(f.work_type_name, f.field_key, f.field_id) for f in work.required_fields] == [(WORK_TYPE, "fk", fields["fk"])]
    gate = work.gates[0]
    assert (gate.name, gate.kind, gate.applies_on, gate.description, gate.allow_override, gate.approver_label) == (
        "שער", "approval", "entry", "פירוט שער", True, "מאשר")
    assert (work.deliverables[0].name, work.deliverables[0].description, work.deliverables[0].required) == ("תוצר", "פירוט תוצר", False)
    assert (work.step_templates[0].name, work.step_templates[0].description, work.step_templates[0].weight) == ("צעד", "פירוט צעד", 1.5)
    assert {(x.from_key, x.to_key, x.kind, x.label, x.requires_reason) for x in d.transitions} == {
        ("start", "work", "advance", "קדימה", True), ("work", "done", "advance", None, False),
        ("done", "work", "reopen", None, True), ("work", "work", "rework", None, False),
    }
    assert wd.validate_draft(s.conn, result.version_id) == []
    assert wd.publish_draft(s, result.definition_id) == result.version_id  # an imported valid template publishes


def test_import_records_audit_rows_in_the_catalog(s):
    imported(s)
    operations = [op for op in audit_ops(s.conn) if op.startswith("workflow")]
    assert operations.count(wd.OP_IMPORTED) == 1 and operations[-1] == wd.OP_IMPORTED
    assert audit_ops(s.conn, wd.KIND_DEFINITION) == [wd.OP_CREATED, wd.OP_IMPORTED]
    assert set(operations) <= set(wd.AUDIT_OPERATIONS)
    assert operations.count(wd.OP_STAGE_ADDED) == 3 and operations.count(wd.OP_TRANSITION_ADDED) == 4
    assert operations.count(wd.OP_GATE_ADDED) == operations.count(wd.OP_DELIVERABLE_ADDED) == operations.count(wd.OP_STEP_ADDED) == 1


def test_import_does_not_modify_its_input_and_the_same_data_can_be_imported_again(s):
    data = template()
    snapshot = copy.deepcopy(data)
    first, second = imported(s, data), imported(s, data)
    assert data == snapshot and first.definition_id != second.definition_id
    a, b = describe(s.conn, first.version_id), describe(s.conn, second.version_id)
    assert lineages(a) and lineages(a).isdisjoint(lineages(b))  # each import is its own lineage, never shared


def test_import_of_a_template_that_would_not_publish(s):
    data = template()
    data["transitions"] = data["transitions"][1:]  # nothing leads out of "start" any more
    before = row_counts(s.conn)
    with pytest.raises(wd.DraftInvalidError) as err:
        imported(s, data)
    assert {p.code for p in err.value.problems} == {"dead_end_stage", "unreachable_stage"}
    assert HEBREW.search(err.value.user_message())
    assert row_counts(s.conn) == before and not s.conn.in_transaction  # not even the definition row
    result = imported(s, data, require_publishable=False)  # work in progress may be imported on purpose
    assert {p.code for p in wd.validate_draft(s.conn, result.version_id)} == {"dead_end_stage", "unreachable_stage"}
    with pytest.raises(wd.DraftInvalidError):
        wd.publish_draft(s, result.definition_id)


def test_import_name_override(s):
    result = imported(s, name="  שם אחר  ")
    assert result.name == "שם אחר" and wd.get_definition(s.conn, result.definition_id).name == "שם אחר"
    before = row_counts(s.conn)
    refuses("required", imported, s, name="  ")
    refuses("too_long", imported, s, name="x" * 201)
    refuses("invalid_value", imported, s, name="a\x07b")
    refuses("invalid_value", imported, s, name=5)
    assert row_counts(s.conn) == before


def test_on_duplicate_must_be_a_known_policy(s):
    before = row_counts(s.conn)
    with pytest.raises(ValueError):
        imported(s, on_duplicate="overwrite")
    assert row_counts(s.conn) == before


def test_imported_definitions_are_never_builtin_or_published(s):
    result = imported(s)
    info = wd.get_definition(s.conn, result.definition_id)
    assert not info.is_builtin and info.published_version_id is None
    assert dataclasses.is_dataclass(result)
    with pytest.raises(dataclasses.FrozenInstanceError):
        result.name = "x"  # type: ignore[misc]
    for key, value in (("builtin", True), ("status", "published"), ("version", 7), ("published", True)):
        invalid(mutated((key,), value), SCHEMA, "unknown_key", key)  # a file cannot claim any of that


# ---------------------------------------------------------------------------------------------- duplicate names


def test_duplicate_names_get_the_catalog_copy_suffix(s):
    seen = [imported(s) for _ in range(4)]
    assert [(r.name, r.renamed) for r in seen] == [
        ("תבנית בדיקה", False), ("תבנית בדיקה (עותק)", True), ("תבנית בדיקה (עותק 2)", True), ("תבנית בדיקה (עותק 3)", True)]
    assert seen[1].name == t("wfdef.name.copy_first", name="תבנית בדיקה")
    assert seen[2].name == t("wfdef.name.copy_nth", name="תבנית בדיקה", n=2)
    assert len({r.definition_id for r in seen}) == 4


def test_duplicate_name_comparison_ignores_case_niqqud_and_surrounding_space(s):
    imported(s, name="Alpha Beta")
    assert imported(s, name=" alpha beta ").name == "alpha beta (עותק)"
    imported(s, name="שלום")
    assert imported(s, name="שָׁלוֹם").renamed
    assert not imported(s, name="Alpha Gamma").renamed


def test_duplicate_name_policy_refuse(s):
    first = imported(s, on_duplicate="refuse")
    assert first.name == "תבנית בדיקה" and not first.renamed
    before = row_counts(s.conn)
    err = refuses("duplicate_name", imported, s, on_duplicate="refuse")
    assert HEBREW.search(err.user_message())
    refuses("duplicate_name", imported, s, name="תבנית בדיקה", on_duplicate="refuse")
    assert row_counts(s.conn) == before  # nothing half-created
    assert imported(s, name="אחר", on_duplicate="refuse").name == "אחר"


def test_archived_definitions_do_not_collide(s):
    first = imported(s)
    wd.archive_definition(s, first.definition_id)
    second = imported(s)
    assert (second.name, second.renamed) == ("תבנית בדיקה", False)
    assert imported(s).name == "תבנית בדיקה (עותק)"


def test_long_names_are_shortened_to_make_room_for_the_suffix(s):
    data = mutated(("name",), "ש" * 200)
    first, second, third = imported(s, data), imported(s, data), imported(s, data)
    assert first.name == "ש" * 200 and not first.renamed
    assert second.renamed and len(second.name) <= 200 and second.name.endswith("(עותק)")
    assert third.renamed and len(third.name) <= 200 and third.name.endswith("(עותק 2)")
    assert len({first.name, second.name, third.name}) == 3


def test_names_with_format_characters_are_kept_verbatim(s):
    data = mutated(("name",), "{name} {n} %s")
    imported(s, data)
    assert imported(s, data).name == "{name} {n} %s (עותק)"


# ---------------------------------------------------------------------------------------------- required fields


def test_required_field_references_resolve_by_work_type_name_and_key(s):
    make_work_type(s, "Lab Work", ("fk", "fl"))
    archived_type, _ = make_work_type(s, "ארכיון סוג", ("fk",))
    s.conn.execute("UPDATE work_type SET archived_at = ? WHERE id = ?", ("2026-01-01T00:00:00Z", archived_type))
    _, other = make_work_type(s, "סוג אחר", ("fk", "fa"))
    s.conn.execute("UPDATE field_definition SET archived_at = ? WHERE id = ?", ("2026-01-01T00:00:00Z", other["fa"]))
    data = template()
    data["stages"][1]["required_fields"] = [
        {"work_type": "lab work", "key": "fl"},  # case does not matter
        {"work_type": " Lab Work ", "key": "fk"},
        {"work_type": "LAB WORK", "key": "fk"},  # the same field twice: silently one
        {"work_type": "Lab Work", "key": "fk"},
        {"work_type": "סוג אחר", "key": "fk"},
        {"work_type": "סוג אחר", "key": "fa"},  # archived field
        {"work_type": "ארכיון סוג", "key": "fk"},  # archived work type
        {"work_type": "אין כזה", "key": "fk"},  # unknown work type
        {"work_type": "Lab Work", "key": "zz"},  # unknown field
    ]
    result = imported(s, data)
    assert result.missing_fields == (
        MissingField("work", "סוג אחר", "fa"), MissingField("work", "ארכיון סוג", "fk"),
        MissingField("work", "אין כזה", "fk"), MissingField("work", "Lab Work", "zz"))
    work = describe(s.conn, result.version_id).stage("work")
    assert [(f.work_type_name, f.field_key) for f in work.required_fields] == [("Lab Work", "fk"), ("Lab Work", "fl"), ("סוג אחר", "fk")]
    with pytest.raises(dataclasses.FrozenInstanceError):
        result.missing_fields[0].stage_key = "x"  # type: ignore[misc]


def test_two_work_types_with_the_same_field_key_are_told_apart(s):
    _, first = make_work_type(s, "סוג א", ("shared",))
    _, second = make_work_type(s, "סוג ב", ("shared",))
    data = template()
    data["stages"][1]["required_fields"] = [{"work_type": "סוג ב", "key": "shared"}, {"work_type": "סוג א", "key": "shared"}]
    result = imported(s, data)
    ids = [f.field_id for f in describe(s.conn, result.version_id).stage("work").required_fields]
    assert sorted(ids) == sorted([first["shared"], second["shared"]])
    assert [(r["work_type"], r["key"]) for r in export_definition(s.conn, result.definition_id)["stages"][1]["required_fields"]] == [
        ("סוג א", "shared"), ("סוג ב", "shared")]


def test_moving_a_template_to_a_workspace_without_the_work_type(s, s2):
    built = build_experiments(s, publish=True)
    text = dump_yaml(export_definition(s.conn, built.definition_id))
    result = import_definition(s2, load_yaml(text))
    assert {(m.stage_key, m.work_type, m.field_key) for m in result.missing_fields} == {
        ("goal", "סוג של ניהול ניסויים", "hypothesis"), ("goal", "סוג של ניהול ניסויים", "objective"),
        ("execute", "סוג של ניהול ניסויים", "protocol_version")}
    d = describe(s2.conn, result.version_id)
    assert all(st.required_fields == () for st in d.stages) and len(d.stages) == 8
    assert wd.validate_draft(s2.conn, result.version_id) == []  # the missing links do not make the draft invalid
    make_work_type(s2, "סוג של ניהול ניסויים", ("objective",))  # a partial match
    again = import_definition(s2, load_yaml(text))
    assert {m.field_key for m in again.missing_fields} == {"hypothesis", "protocol_version"}
    assert [f.field_key for f in describe(s2.conn, again.version_id).stage("goal").required_fields] == ["objective"]


# ---------------------------------------------------------------------------------------------- round trips

SHAPES = {
    "experiments-draft": lambda x: build_experiments(x),
    "experiments-published": lambda x: build_experiments(x, publish=True),
    "lifecycle-draft": lambda x: build_lifecycle(x),
    "lifecycle-published": lambda x: build_lifecycle(x, publish=True),
}


@pytest.mark.parametrize("shape", sorted(SHAPES))
def test_export_then_import_reproduces_the_definition_in_another_workspace(s, s2, shape):
    built = SHAPES[shape](s)
    exported = export_definition(s.conn, built.definition_id)
    text = dump_yaml(exported)
    make_work_type(s2, "סוג של ניהול ניסויים", ("objective", "hypothesis", "protocol_version"))
    result = import_definition(s2, load_yaml(text))
    assert result.missing_fields == () and not result.renamed
    assert export_definition(s2.conn, result.definition_id) == exported
    assert dump_yaml(export_definition(s2.conn, result.definition_id)) == text
    assert wd.validate_draft(s2.conn, result.version_id) == []
    wd.publish_draft(s2, result.definition_id)
    assert export_definition(s2.conn, result.definition_id) == exported  # and it publishes as it was
    again = import_definition(s2, export_definition(s2.conn, result.definition_id), name="שלישי")  # fixed point
    assert {**export_definition(s2.conn, again.definition_id), "name": exported["name"]} == exported


def test_importing_an_export_into_the_same_workspace_makes_a_copy(s):
    built = build_experiments(s, publish=True)
    exported = export_definition(s.conn, built.definition_id)
    result = import_definition(s, exported)
    assert result.renamed and result.name == "ניהול ניסויים (עותק)" and result.missing_fields == ()
    assert {**export_definition(s.conn, result.definition_id), "name": exported["name"]} == exported
    assert wd.get_definition(s.conn, built.definition_id).published_version_id == built.version_id  # the original is untouched
    assert lineages(describe(s.conn, built.version_id)).isdisjoint(lineages(describe(s.conn, result.version_id)))


def test_canonical_form_is_a_fixed_point_of_import_and_export(s):
    result = imported(s)
    canonical = export_definition(s.conn, result.definition_id)
    assert canonical["stages"][0]["color"] == "#a1b2c3"  # normalized (lower case), everything else explicit
    second = import_definition(s, canonical, name="שני")
    assert {**export_definition(s.conn, second.definition_id), "name": canonical["name"]} == canonical


# ---------------------------------------------------------------------------------------------- inert strings

INERT = [
    "'; DROP TABLE stage_def; --", "<script>alert(1)</script>", "{name} {0} %s %(x)s {{7*7}}", "$(rm -rf $HOME)",
    "`calc` & del *.*", "${HOME} %PATH%", "=cmd|' /C calc'!A0", "@SUM(1+1)", "\\n literal backslash n",
    "<?xml version='1.0'?><!DOCTYPE x [<!ENTITY e SYSTEM 'x'>]>", "שָׁלוֹם עוֹלָם", "emoji 🙂 text", "ל\u200frtl\u200eltr",
    "NULL", "None", "0", "1e3", "yes", "- not a list", "key: value", "# not a comment", "*not an alias", "&not-an-anchor",
    "!not-a-tag", "SELECT * FROM audit_log WHERE 1=1", "\" OR \"\"=\"", "100% בטוח",
]


def test_odd_but_legal_strings_are_stored_and_exported_verbatim(s):
    data = template()
    data["stages"] = [
        {"key": f"s{i:02d}", "name": f"{value}", "description": INERT[(i + 1) % len(INERT)], "owner": INERT[(i + 2) % len(INERT)],
         **({"initial": True} if i == 0 else {}), **({"terminal": True} if i == len(INERT) - 1 else {})}
        for i, value in enumerate(INERT)
    ]
    data["transitions"] = [{"from": f"s{i:02d}", "to": f"s{i + 1:02d}", "kind": "advance"} for i in range(len(INERT) - 1)]
    data["name"] = INERT[0]
    data["description"] = INERT[10]
    for through_yaml in (False, True):
        source = load_yaml(dump_yaml(data)) if through_yaml else data
        result = imported(s, source, name=f"בדיקה {through_yaml}")
        d = describe(s.conn, result.version_id)
        assert [st.name for st in d.stages] == INERT
        assert [st.description for st in d.stages] == [INERT[(i + 1) % len(INERT)] for i in range(len(INERT))]
        assert [st.owner_label for st in d.stages] == [INERT[(i + 2) % len(INERT)] for i in range(len(INERT))]
        exported = export_definition(s.conn, result.definition_id)
        assert exported["description"] == INERT[10] and [x["name"] for x in exported["stages"]] == INERT
        assert load_yaml(dump_yaml(exported)) == exported
    tables = {r[0] for r in s.conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert {"stage_def", "audit_log", "workflow_definition"} <= tables  # nothing was executed
    assert s.conn.execute("SELECT COUNT(*) FROM stage_def").fetchone()[0] == 2 * len(INERT)


# ---------------------------------------------------------------------------------------------- atomicity


def fail_nth(monkeypatch, name: str, n: int, exc: Exception) -> None:
    real = getattr(wd, name)
    calls = {"n": 0}

    def wrapper(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == n:
            raise exc
        return real(*args, **kwargs)

    monkeypatch.setattr(wd, name, wrapper)


@pytest.mark.parametrize(
    ("name", "n"),
    [("create_definition", 1), ("add_stage", 1), ("add_stage", 3), ("add_required_field", 1), ("add_gate", 1),
     ("add_deliverable", 1), ("add_step_template", 1), ("add_transition", 1), ("add_transition", 4)],
)
def test_a_failure_anywhere_during_import_rolls_everything_back(s, monkeypatch, name, n):
    make_work_type(s, WORK_TYPE, ("fk",))
    before = row_counts(s.conn)
    fail_nth(monkeypatch, name, n, RuntimeError("disk full"))
    with pytest.raises(RuntimeError):
        imported(s)
    assert row_counts(s.conn) == before and not s.conn.in_transaction
    assert not wd.list_definitions(s.conn, include_archived=True)
    monkeypatch.undo()
    assert imported(s).name == "תבנית בדיקה"  # and the workspace is fully usable afterwards


def test_the_final_audit_write_failing_rolls_back_the_whole_import(s, monkeypatch):
    make_work_type(s, WORK_TYPE, ("fk",))
    before = row_counts(s.conn)
    real = s.record

    def flaky(*args, **kwargs):
        if wd.OP_IMPORTED in args:
            raise RuntimeError("disk full")
        return real(*args, **kwargs)

    monkeypatch.setattr(s, "record", flaky)
    with pytest.raises(RuntimeError):
        imported(s)
    assert row_counts(s.conn) == before and not s.conn.in_transaction


@pytest.mark.parametrize("name", ["add_stage", "add_gate", "add_transition", "add_deliverable", "add_step_template"])
def test_a_rule_the_preflight_does_not_know_becomes_a_clean_import_error(s, monkeypatch, name):
    before = row_counts(s.conn)
    fail_nth(monkeypatch, name, 1, ValidationError("wf_limit_reached", limit=1))
    with pytest.raises(WorkflowImportError) as err:
        imported(s)
    assert (err.value.code, err.value.reason_code) == ("wf_import_schema", "rejected")
    assert "wf_limit_reached" in err.value.detail and HEBREW.search(err.value.user_message())
    assert row_counts(s.conn) == before and not s.conn.in_transaction


def test_invalid_content_late_in_the_file_leaves_no_trace(s):
    data = template()
    data["stages"][2]["name"] = "a\x07b"  # the third stage is bad: the first two must not be written either
    before = row_counts(s.conn)
    invalid(data, UNSAFE, "control", "stages[2].name")
    with pytest.raises(WorkflowImportError):
        imported(s, data)
    assert row_counts(s.conn) == before


# ---------------------------------------------------------------------------------------------- read-only


def test_import_refuses_a_read_only_session_before_looking_at_anything(ro_session):
    before = row_counts(ro_session.conn)
    for data in (template(), {"junk": 1}, None, "text", 5):
        with pytest.raises(ReadOnlyWorkspace):
            import_definition(ro_session, data)
    with pytest.raises(ReadOnlyWorkspace):
        import_definition(ro_session, template(), on_duplicate="nonsense")
    assert row_counts(ro_session.conn) == before


def test_export_and_validation_work_read_only_and_write_nothing(make_workspace):
    path = make_workspace(seed=None)
    rw = ws.open_workspace(path, read_only=False, actor="בודק")
    built = build_experiments(rw, publish=True)
    wd.ensure_draft(rw, built.definition_id)
    rw.close()
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    names = sorted(os.listdir(path.parent))
    ro = ws.open_workspace(path, read_only=True, actor="בודק")
    try:
        exported = export_definition(ro.conn, built.definition_id)
        text = dump_yaml(exported)
        assert validate_template(load_yaml(text)).stage_names[0] == "הגדרת מטרת הניסוי"
        draft = wd.draft_version(ro.conn, built.definition_id)
        assert export_definition(ro.conn, built.definition_id, version_id=draft.id) == exported
        with pytest.raises(ReadOnlyWorkspace):
            import_definition(ro, load_yaml(text))
    finally:
        ro.close()
    assert hashlib.sha256(path.read_bytes()).hexdigest() == digest and sorted(os.listdir(path.parent)) == names


# ================================================================================================== static guarantees

CORE = pathlib.Path(wio.__file__).parent
IO_SOURCE = (CORE / "workflow_io.py").read_text(encoding="utf-8")


def test_only_safe_yaml_entry_points_are_used():
    tree = ast.parse(IO_SOURCE)
    attributes = {
        node.attr for node in ast.walk(tree)
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "yaml"
    }
    allowed = {
        "safe_load", "safe_dump", "parse", "YAMLError", "Event", "CSafeLoader", "SafeLoader", "DocumentStartEvent",
        "MappingStartEvent", "MappingEndEvent", "SequenceStartEvent", "SequenceEndEvent", "ScalarEvent", "AliasEvent",
    }
    assert attributes <= allowed, attributes - allowed
    assert {"safe_load", "safe_dump", "parse"} <= attributes
    for banned in ("yaml.load(", "yaml.load_all", "unsafe_load", "full_load", "FullLoader", "UnsafeLoader", "yaml.dump(",
                   "yaml.Loader", "add_constructor", "add_multi_constructor", "pickle", "marshal", "eval(", "exec(",
                   "subprocess", "os.system", "__import__", "importlib"):
        assert banned not in IO_SOURCE, banned
    for node in ast.walk(tree):  # every event scan names a safe loader
        if isinstance(node, ast.Assign) and any(isinstance(x, ast.Name) and x.id == "loader" for x in node.targets):
            assert "SafeLoader" in ast.unparse(node.value) and "Unsafe" not in ast.unparse(node.value)
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)]
    assert not [n for n in calls if n.func.id in ("eval", "exec", "compile", "__import__")]
    assert [ast.unparse(n.args[1]) for n in calls if n.func.id == "open"] == ["'rb'"]  # the only open() reads bytes


def test_no_other_workflow_module_touches_yaml_or_the_filesystem():
    for name in ("workflow_defs.py", "workflow_defs_model.py", "workflow_defs_validate.py", "workflow_defs_diff.py",
                 "workflow_defs_text.py"):
        source = (CORE / name).read_text(encoding="utf-8")
        assert not re.search(r"^\s*(import|from)\s+(yaml|os|pathlib|shutil|subprocess|socket)\b", source, re.M), name


def _reasons_used() -> set[str]:
    used: set[str] = set()
    for node in ast.walk(ast.parse(IO_SOURCE)):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if node.func.id in ("_schema", "_unsafe") and isinstance(node.args[0], ast.Constant):
                used.add(node.args[0].value)
            if node.func.id == "WorkflowImportError" and len(node.args) >= 2 and isinstance(node.args[1], ast.Constant):
                used.add(node.args[1].value)
        if (isinstance(node, ast.Return) and isinstance(node.value, ast.Tuple) and len(node.value.elts) == 2
                and isinstance(node.value.elts[1], ast.Constant) and isinstance(node.value.elts[1].value, str)):
            used.add(node.value.elts[1].value)  # _plain_violation returns (path, reason)
    for node in ast.walk(ast.parse((CORE / "workflow_defs.py").read_text(encoding="utf-8"))):
        if isinstance(node, ast.FunctionDef) and node.name == "text_problem":
            used |= {r.value.value for r in ast.walk(node) if isinstance(r, ast.Return) and isinstance(r.value, ast.Constant)
                     and isinstance(r.value.value, str)}
    return used


def test_import_reason_catalog_matches_the_reasons_the_code_can_give():
    catalog = {key.rsplit(".", 1)[1] for key in STRINGS if key.startswith("wfdef.import.reason.")}
    used = _reasons_used()
    assert used == catalog, (used - catalog, catalog - used)
    assert all(HEBREW.search(STRINGS[f"wfdef.import.reason.{r}"]) for r in catalog)


def test_every_import_error_code_is_reachable_has_a_hebrew_message_and_a_reason():
    examples = {
        "wf_import_unreadable": lambda: load_yaml("a: ["),
        "wf_import_too_large": lambda: load_yaml("a" * (MAX_BYTES + 1)),
        "wf_import_too_complex": lambda: load_yaml("[" * 11),
        "wf_import_unsafe": lambda: load_yaml("a: !!binary x"),
        "wf_import_schema": lambda: validate_template({}),
        "wf_import_version": lambda: validate_template(mutated(("schema_version",), 2)),
    }
    catalog = {k.split(".", 1)[1] for k in STRINGS if k.startswith("error.wf_import_")}
    assert set(examples) == catalog == set(re.findall(r'"(wf_import_[a-z_]+)"', IO_SOURCE))
    for code, make in examples.items():
        with pytest.raises(WorkflowImportError) as err:
            make()
        e = err.value
        message = e.user_message()
        assert e.code == code and HEBREW.search(message) and "{" not in message and message != t("error.unexpected")
        assert isinstance(e, ValidationError) and e.reason_code and e.path
        if code in ("wf_import_unsafe", "wf_import_schema"):
            assert e.params["reason"] in message and e.path in message
        assert e.detail and not HEBREW.search(e.detail)  # technical detail stays in English, for the log


# ================================================================================================== review hardening
# Regression tests for the defects an independent review found in the importer/exporter (huge numbers, path-like
# text the builder used to accept, invisible names, unbounded echo of hostile keys).

REQUIRED_TEXT = {
    ("name",), ("stages", 0, "name"), ("stages", 1, "required_fields", 0, "work_type"), ("stages", 1, "gates", 0, "name"),
    ("stages", 1, "deliverables", 0, "name"), ("stages", 1, "steps", 0, "name"),
}
BLANKS = ["\u200b", "\u200e", "\u200f", "\u200c\u200d", "\u2060", "\ufeff", "\u200f\u200e\u200f", " \u200b\u00a0", "\u3164",
          "\u0301", "\u00ad"]
STEP_WEIGHT = ("stages", 1, "steps", 0, "weight")
HUGE_WEIGHTS = [10**400, -(10**400), 10**4000, 2**1024, int(sys.float_info.max) + 2**970, -(2**1024)]


# ------------------------------------------------------------------------------------------------ numbers


@pytest.mark.parametrize("weight", HUGE_WEIGHTS, ids=lambda w: f"{len(str(abs(w)))}-digits{'-neg' if w < 0 else ''}")
def test_integer_weights_beyond_the_float_range_are_a_clean_schema_error(s, weight):
    data = mutated(STEP_WEIGHT, weight)
    invalid(data, SCHEMA, "bad_value", "stages[1].steps[0].weight")
    again = load_yaml(dump_yaml(data))  # the same value read from a file
    assert again == data
    invalid(again, SCHEMA, "bad_value", "stages[1].steps[0].weight")
    before = row_counts(s.conn)
    with pytest.raises(WorkflowImportError) as err:
        import_definition(s, data, require_publishable=False)
    assert (err.value.code, err.value.reason_code) == (SCHEMA, "bad_value") and HEBREW.search(err.value.user_message())
    assert row_counts(s.conn) == before


def test_a_huge_weight_in_a_yaml_document_is_refused_like_any_bad_value(s):
    text = dump_yaml(template()).replace("weight: 1.5", "weight: " + "9" * 400)
    assert "9" * 400 in text
    refuses(SCHEMA, import_definition, s, load_yaml(text))
    assert s.conn.execute("SELECT COUNT(*) FROM workflow_definition").fetchone()[0] == 0


@pytest.mark.parametrize("weight", [int(sys.float_info.max), 10**308, sys.float_info.max, sys.float_info.min, 5e-324, 1, 0.5])
def test_the_largest_and_smallest_finite_weights_import_and_export(s, weight):
    result = imported(s, mutated(STEP_WEIGHT, weight))
    exported = export_definition(s.conn, result.definition_id)
    assert exported["stages"][1]["steps"][0]["weight"] == float(weight)
    assert load_yaml(dump_yaml(exported)) == exported


@pytest.mark.parametrize("weight", [True, False, "1", None, [1], {"a": 1}])
def test_weights_of_the_wrong_type_stay_refused(weight):
    if weight is None:
        assert validate_template(mutated(STEP_WEIGHT, None)).step_count == 1  # "no weight" is allowed
    else:
        invalid(mutated(STEP_WEIGHT, weight), SCHEMA, "bad_type", "stages[1].steps[0].weight")


# ------------------------------------------------------------------------------------------------ invisible text


@pytest.mark.parametrize(("path", "multiline"), STRING_FIELDS, ids=FIELD_IDS)
def test_text_of_invisible_characters_is_empty_in_every_field(path, multiline):
    for blank in BLANKS:
        if path in REQUIRED_TEXT:
            invalid(mutated(path, blank), SCHEMA, "empty", dotted(path), note=blank)
        else:
            assert validate_template(mutated(path, blank)), blank  # optional text: simply "none"
    assert validate_template(mutated(("description",), BLANKS[0])).description is None


def test_optional_invisible_text_is_imported_as_none(s):
    data = mutated(("stages", 0, "owner"), "\u200f\u200e")
    data["description"] = "\u200b"
    result = imported(s, data)
    assert describe(s.conn, result.version_id).stages[0].owner_label is None
    assert wd.get_definition(s.conn, result.definition_id).description is None


def test_invisible_characters_next_to_real_text_are_kept_by_the_importer(s):
    data = mutated(("stages", 0, "name"), "\u200fשלב\u200e")
    result = imported(s, data)
    assert describe(s.conn, result.version_id).stages[0].name == "\u200fשלב\u200e"


def test_a_template_name_that_differs_only_by_invisible_marks_is_a_duplicate(s):
    imported(s, mutated(("name",), "ניסוי"))
    assert imported(s, mutated(("name",), "ניסוי\u200f")).name == "ניסוי\u200f (עותק)"
    refuses("duplicate_name", imported, s, mutated(("name",), "\u200eניסוי"), on_duplicate="refuse")


# ------------------------------------------------------------------------------------------------ builder == importer

TOKENS = ["C:", "c", ":", "\\", "/", "//", "\\\\", "http", "://", "file:", "..", "א", "ב ", " ", "A", "B", "1", "\u200f", "\uff1a",
          "\uff0f", "ג", ".", "x=", '"', "(", "יחס ", "data:", "?", "~", "$", "%", "\u200b", "ftp", "דוח"]


def random_texts(count: int, seed: int) -> list[str]:
    rng = random.Random(seed)
    return ["".join(rng.choice(TOKENS) for _ in range(rng.randint(1, 7))) for _ in range(count)]


def test_what_the_builder_stores_can_always_be_exported_and_imported_again(s):
    base = make_linear(s, "מסע", ("א", "ב"))
    stage = next(iter(base.stages.values()))
    stored = refused = 0
    for number, text in enumerate(random_texts(700, 20260401)):
        try:
            wd.update_stage(s, stage, description=text, owner_label=text)
        except ValidationError as exc:
            assert exc.code == "wf_path_like_text", (text, exc.code)
            refused += 1
            # ... and the importer refuses exactly the same text
            invalid(mutated(("stages", 0, "description"), text), UNSAFE, "path", "stages[0].description", note=text)
            continue
        stored += 1
        data = export_definition(s.conn, base.definition_id)
        validate_template(load_yaml(dump_yaml(data)))  # never refused
        if number % 35 == 0:
            result = import_definition(s, load_yaml(dump_yaml(data)), name=f"עותק {number}", require_publishable=False)
            assert export_definition(s.conn, result.definition_id)["stages"] == data["stages"]
    assert stored > 100 and refused > 100, (stored, refused)  # the generator exercises both outcomes


@pytest.mark.parametrize("text", PATHLIKE[:12] + ["//server/share/x", "יחס A:/B", "ｃ：＼ｘ"])
def test_the_importer_name_override_uses_the_builders_rule(s, text):
    before = row_counts(s.conn)
    refuses("wf_path_like_text", import_definition, s, template(), name=text)
    assert row_counts(s.conn) == before


# ------------------------------------------------------------------------------------------------ bounded echo

INJECTION_POINTS = [
    (), ("stages", 0), ("stages", 1, "gates", 0), ("stages", 1, "deliverables", 0), ("stages", 1, "steps", 0),
    ("stages", 1, "required_fields", 0), ("transitions", 0),
]


def with_key(point: tuple, key: str) -> dict:
    data = template()
    node = data
    for step in point:
        node = node[step]
    node[key] = 1
    return data


@pytest.mark.parametrize("point", INJECTION_POINTS, ids=lambda p: dotted(p) or "root")
def test_an_enormous_unknown_key_is_never_echoed_whole(point):
    hostile = "x" * 100_000
    with pytest.raises(WorkflowImportError) as err:
        validate_template(with_key(point, hostile))
    e = err.value
    assert (e.code, e.reason_code) == (SCHEMA, "unknown_key")
    assert len(e.path) <= PATH_DISPLAY_MAX and e.path.endswith("\u2026") and e.path.startswith(dotted(point))
    assert len(e.user_message()) < 600 and "x" * 150 not in e.user_message() and HEBREW.search(e.user_message())
    assert len(e.detail) <= DETAIL_MAX and len(str(e)) < 700


def test_keys_with_control_or_bidi_characters_are_shown_as_replacement_characters():
    hostile = "a\nb\u202ec\x00d\u2028e\u200ff"
    with pytest.raises(WorkflowImportError) as err:
        validate_template(with_key((), hostile))
    e = err.value
    assert all(unicodedata.category(ch)[0] != "C" and ch not in "\u2028\u2029" for ch in e.path), ascii(e.path)
    assert e.path == "a\ufffdb\ufffdc\ufffdd\ufffde\ufffdf"
    assert "\n" not in e.user_message() and "\u202e" not in e.user_message()


@pytest.mark.parametrize("length", [PATH_DISPLAY_MAX - 1, PATH_DISPLAY_MAX, PATH_DISPLAY_MAX + 1, 10_000])
def test_paths_are_cut_exactly_at_the_display_limit(length):
    key = "k" * length
    with pytest.raises(WorkflowImportError) as err:
        validate_template(with_key((), key))
    path = err.value.path
    assert len(path) == min(length, PATH_DISPLAY_MAX)
    assert (path == key) == (length <= PATH_DISPLAY_MAX) and (path.endswith("\u2026")) == (length > PATH_DISPLAY_MAX)


def test_hostile_keys_in_yaml_text_are_bounded_too():
    big = "x" * 100_000  # YAML only allows such long keys in the explicit "? key" form
    for text, code in [
        (f"format: {FORMAT_ID}\nschema_version: 1\nname: n\nstages: []\n? {big}\n: 1\n", SCHEMA),  # unknown key
        (f"? {big}\n: 1\n? {big}\n: 2\n", SCHEMA),  # duplicate key (found by the event scan)
        (f"? {big}\n: !!binary x\n", UNSAFE),  # tag on a value under a huge key
        (f"? {big}\n: 2020-01-01\n", UNSAFE),  # a date under a huge key (plain-data check)
    ]:
        with pytest.raises(WorkflowImportError) as err:
            validate_template(load_yaml(text))
        e = err.value
        assert e.code == code and len(e.path) <= PATH_DISPLAY_MAX, (code, len(e.path))
        assert len(e.user_message()) < 600 and len(e.detail) <= DETAIL_MAX


def test_parser_messages_that_quote_the_input_are_cut():
    for text in ("a: [" + "x" * 100_000, "a: \"" + "y" * 100_000, "k: " + "z" * 10 + "\n  bad: [\n" + "w" * 50_000 + "\n}"):
        with pytest.raises(WorkflowImportError) as err:
            load_yaml(text)
        assert err.value.code == "wf_import_unreadable" and len(err.value.detail) <= DETAIL_MAX
        assert len(err.value.user_message()) < 600


@pytest.mark.parametrize(("found", "shown"), [(2, 2), (999_999, 999_999), (1_000_000, "999999+"), (10**4000, "999999+")])
def test_an_unsupported_schema_version_is_shown_in_bounded_form(found, shown):
    e = invalid(mutated(("schema_version",), found), "wf_import_version", "bad_value", "schema_version")
    assert e.params["found"] == shown and e.params["supported"] == SCHEMA_VERSION
    assert len(e.user_message()) < 300 and HEBREW.search(e.user_message())


def test_error_objects_keep_their_documented_shape_for_short_values():
    e = invalid(mutated(("stages", 1, "gates", 0, "kind"), "magic"), SCHEMA, "bad_value", "stages[1].gates[0].kind")
    assert e.detail == "stages[1].gates[0].kind: bad_value" and e.path in e.user_message()
    custom = WorkflowImportError("wf_import_unreadable", "syntax", detail="x" * 10_000)
    assert len(custom.detail) == DETAIL_MAX and custom.path == "$"


# ------------------------------------------------------------------------------------------------ export refusals

UNEXPORTABLE_TYPE_NAMES = ["יחס A:/B", "C:\\labs\\ניסוי", "https://lab.example/types", "שם\nשורה", "שם\u202eרע", "ש" * 201,
                           "a\x00b", "\u200b\u200f", "//server/share"]


@pytest.mark.parametrize("name", UNEXPORTABLE_TYPE_NAMES, ids=lambda n: ascii(n)[:30])
def test_export_refuses_a_work_type_name_the_importer_would_refuse(s, name):
    _type, fields = make_work_type(s, name, ("fk",))
    built = make_linear(s, "ייצוא", ("א", "ב"))
    wd.add_required_field(s, next(iter(built.stages.values())), fields["fk"])
    before = row_counts(s.conn)
    err = refuses("wf_export_work_type_name", export_definition, s.conn, built.definition_id)
    message = err.user_message()
    assert HEBREW.search(message) and "{" not in message and message != t("error.unexpected")
    assert len(message) < 400 and all(unicodedata.category(ch)[0] != "C" for ch in err.params["name"])
    assert row_counts(s.conn) == before


def test_export_still_works_for_ordinary_work_type_names_and_other_definitions(s):
    _good, good_fields = make_work_type(s, "יחס 3:1 (מעבדה)", ("fk",))
    _bad, bad_fields = make_work_type(s, "https://lab.example/types", ("fk",))
    clean = make_linear(s, "נקי", ("א", "ב"))
    wd.add_required_field(s, next(iter(clean.stages.values())), good_fields["fk"])
    dirty = make_linear(s, "מלוכלך", ("א", "ב"))
    wd.add_required_field(s, next(iter(dirty.stages.values())), bad_fields["fk"])
    data = export_definition(s.conn, clean.definition_id)
    assert data["stages"][0]["required_fields"] == [{"work_type": "יחס 3:1 (מעבדה)", "key": "fk"}]
    assert validate_template(load_yaml(dump_yaml(data)))
    refuses("wf_export_work_type_name", export_definition, s.conn, dirty.definition_id)
    # renaming the type removes the obstacle
    s.conn.execute("UPDATE work_type SET name = ?, name_norm = ? WHERE id = ?", ("סוג תקין", "סוג תקין", _bad))
    assert export_definition(s.conn, dirty.definition_id)["stages"][0]["required_fields"][0]["work_type"] == "סוג תקין"


def test_export_refusal_also_applies_to_a_read_only_session(make_workspace):
    path = make_workspace(seed=None)
    rw = ws.open_workspace(path, read_only=False, actor="בודק")
    _t, fields = make_work_type(rw, "C:\\x\\y", ("fk",))
    built = make_linear(rw, "קריאה", ("א", "ב"))
    wd.add_required_field(rw, next(iter(built.stages.values())), fields["fk"])
    rw.close()
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    ro = ws.open_workspace(path, read_only=True, actor="בודק")
    try:
        refuses("wf_export_work_type_name", export_definition, ro.conn, built.definition_id)
    finally:
        ro.close()
    assert hashlib.sha256(path.read_bytes()).hexdigest() == digest


@pytest.mark.parametrize("big", [2**63, 2**70, -(2**70)])
def test_export_of_an_id_beyond_the_database_range_is_not_found(s, big):
    built = make_linear(s, "מזהה", ("א", "ב"))
    refuses("entity_not_found", export_definition, s.conn, big)
    refuses("entity_not_found", export_definition, s.conn, built.definition_id, version_id=big)


def test_export_catalog_message_exists_and_is_hebrew():
    key = "error.wf_export_work_type_name"
    assert key in STRINGS and HEBREW.search(STRINGS[key]) and "{name}" in STRINGS[key]
    assert "error.wf_path_like_text" in STRINGS and HEBREW.search(STRINGS["error.wf_path_like_text"])
