"""Adversarial review tests for the people and classification services.

Written by an independent reviewer, not by the author of ``core/people.py`` / ``core/classification.py``. They
attack the services with hostile input (invisible and bidirectional characters, lone surrogates, garbage ids),
raw-SQL data the services did not write, long random operation sequences checked against invariants, and
read-only sessions checked byte for byte.

Tests named ``test_defect_*`` document REAL defects: they fail until the service is fixed. Every other test
passes today and guards behaviour the specification demands.
"""

from __future__ import annotations

import hashlib
import inspect
import json
import random
import sqlite3
import unicodedata
from pathlib import Path

import pytest

from researchmanager.core import classification as c
from researchmanager.core import people as p
from researchmanager.core import store
from researchmanager.core.constants import STATES
from researchmanager.database.connection import tx
from researchmanager.errors import ReadOnlyWorkspace, ValidationError
from researchmanager.i18n import t

# ------------------------------------------------------------------------------------------------ helpers

HEBREW = range(0x0590, 0x0600)


def refuse(codes, fn, *args, **kwargs) -> ValidationError:
    """The call must raise a ValidationError with one of *codes* and a real, Hebrew user message."""
    allowed = {codes} if isinstance(codes, str) else set(codes)
    with pytest.raises(ValidationError) as info:
        fn(*args, **kwargs)
    err = info.value
    assert err.code in allowed, (err.code, allowed, args, kwargs)
    message = err.user_message()
    assert message != t("error.unexpected"), f"no catalog message (or bad placeholders) for {err.code}"
    assert any(ord(ch) in HEBREW for ch in message), message
    return err


def count(conn, table) -> int:
    return conn.execute("SELECT COUNT(*) FROM " + table).fetchone()[0]


def audit_rows(conn, kind=None, entity_id=None):
    sql, args = "SELECT * FROM audit_log WHERE 1 = 1", []
    if kind is not None:
        sql += " AND entity_kind = ?"
        args.append(kind)
    if entity_id is not None:
        sql += " AND entity_id = ?"
        args.append(entity_id)
    return conn.execute(sql + " ORDER BY id", args).fetchall()


def ops(conn, kind, entity_id=None):
    return [r["operation"] for r in audit_rows(conn, kind, entity_id)]


def raw_label(conn, name, semantic, *, default=0, sort_order=0, archived=False):
    """Insert a status label with raw SQL (bypassing the service)."""
    stamp = store.now()
    return conn.execute(
        "INSERT INTO status_label (uid, name, name_norm, semantic, sort_order, is_default, archived_at,"
        " created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
        (f"u-{name}", name, store.norm(name), semantic, sort_order, default, stamp if archived else None, stamp, stamp),
    ).lastrowid


def raw_priority(conn, name, rank, *, archived=False):
    stamp = store.now()
    return conn.execute(
        "INSERT INTO priority_level (uid, name, name_norm, rank, archived_at, created_at, updated_at)"
        " VALUES (?,?,?,?,?,?,?)",
        (f"u-{name}", name, store.norm(name), rank, stamp if archived else None, stamp, stamp),
    ).lastrowid


def raw_subject(conn, name, parent_id=None, *, archived=False, sort_order=0):
    stamp = store.now()
    return conn.execute(
        "INSERT INTO subject (uid, parent_id, name, name_norm, sort_order, archived_at, created_at, updated_at)"
        " VALUES (?,?,?,?,?,?,?,?)",
        (f"u-{name}-{parent_id}", parent_id, name, store.norm(name), sort_order, stamp if archived else None, stamp, stamp),
    ).lastrowid


def new_project(session, name="פרויקט", **extra):
    return store.insert(session, "project", {"name": name, "name_norm": store.norm(name), **extra}, kind="project")


def new_task(session, title="משימה", **extra):
    return store.insert(session, "task", {"title": title, "title_norm": store.norm(title), **extra}, kind="task")


def member(conn, table, owner_id, person_id, role):
    column = "project_id" if table == "project_member" else "task_id"
    conn.execute(
        f"INSERT INTO {table} ({column}, person_id, role, created_at) VALUES (?,?,?,?)",  # noqa: S608 - test table names
        (owner_id, person_id, role, store.now()),
    )


class Boom(RuntimeError):
    pass


# Characters with no visible glyph. A name made only of them is "empty" to a human.
INVISIBLE_ONLY = [
    "\u200b",  # zero width space
    "\u200c",  # zero width non-joiner
    "\u200d",  # zero width joiner
    "\u200e",  # left-to-right mark
    "\u200f",  # right-to-left mark
    "\u061c",  # Arabic letter mark
    "\u2060",  # word joiner
    "\ufeff",  # byte order mark / zero width no-break space
    "\u00ad",  # soft hyphen
    "\u202e",  # right-to-left override
    "\u2066\u2069",  # empty LTR isolate
    "\u200f\u200f",
    " \u200b ",
]
# Bidirectional marks and isolates that end up in pasted Hebrew text (and in text copied from an ltr() display).
BIDI_NOISE = ["\u200f", "\u200e", "\u061c", "\u202a", "\u202b", "\u202c", "\u202d", "\u202e", "\u2066", "\u2067", "\u2068", "\u2069"]


def is_format_char(ch: str) -> bool:
    return unicodedata.category(ch) == "Cf"


# ------------------------------------------------------------------------------------------------ creators by kind


def creators(session):
    return {
        "category": lambda name, **kw: c.create_category(session, name, **kw),
        "tag": lambda name, **kw: c.create_tag(session, name, **kw),
        "subject": lambda name, **kw: c.create_subject(session, name, **kw),
        "priority": lambda name, **kw: c.create_priority(session, name, **kw),
        "status_label": lambda name, **kw: c.create_status_label(session, name, "in_progress", **kw),
        "person": lambda name, **kw: p.create_person(session, name, **kw),
    }


KIND_NAMES = ["category", "tag", "subject", "priority", "status_label", "person"]


# ================================================================================================ DEFECTS


@pytest.mark.parametrize("kind", KIND_NAMES)
def test_defect_names_made_only_of_invisible_characters_are_refused(bare_session, kind):
    """A name that shows nothing on screen is an empty name (the service already refuses niqqud-only names)."""
    create = creators(bare_session)[kind]
    accepted = []
    for text in INVISIBLE_ONLY:
        try:
            create(text)
        except ValidationError as err:
            if err.code not in {"required", "invalid_value"}:  # e.g. duplicate_name: an earlier one was stored
                accepted.append(text)
        else:
            accepted.append(text)
    assert not accepted, f"{kind}: invisible-only names were stored: {[ascii(a) for a in accepted]}"


@pytest.mark.parametrize("kind", KIND_NAMES)
def test_defect_bidi_marks_do_not_defeat_the_uniqueness_rule(bare_session, kind):
    """Pasted Hebrew text routinely carries an RLM/LRM or isolates; the 'same' name must still be a duplicate."""
    create = creators(bare_session)[kind]
    create("רכש")
    leaked = []
    for variant in ["רכש\u200f", "\u200fרכש", "\u2067רכש\u2069", "רכש\u200e", "ר\u200fכש"]:
        try:
            create(variant)
        except ValidationError as err:
            assert err.code in {"duplicate_name", "invalid_value"}, (kind, variant, err.code)
        else:
            leaked.append(variant)
    assert not leaked, f"{kind}: visually identical names were accepted as new rows: {[ascii(v) for v in leaked]}"


@pytest.mark.parametrize("kind", ["category", "tag", "subject", "priority", "status_label", "person"])
def test_defect_stored_names_never_contain_invisible_format_characters(bare_session, kind):
    create = creators(bare_session)[kind]
    try:
        row_id = create("\u2066שם\u2069 \u200fראשון")
    except ValidationError:
        return  # refusing such text is an acceptable fix too
    table = {"priority": "priority_level", "person": "person"}.get(kind, kind)
    column = "display_name" if kind == "person" else "name"
    stored = bare_session.conn.execute(f"SELECT {column} FROM {table} WHERE id = ?", (row_id,)).fetchone()[0]  # noqa: S608
    assert not any(is_format_char(ch) for ch in stored), ascii(stored)


@pytest.mark.parametrize("noise", BIDI_NOISE)
def test_defect_emails_with_bidi_marks_are_not_stored_verbatim(bare_session, noise):
    """An address copied from the (LTR-isolated) person page or from a Hebrew document must stay deliverable."""
    for pasted in (f"dana@example.org{noise}", f"{noise}dana@example.org", f"dana{noise}@example.org"):
        try:
            cleaned = p.clean_email(pasted)
        except ValidationError as err:
            assert err.code == "invalid_email"
            continue
        assert cleaned is not None and not any(is_format_char(ch) for ch in cleaned), ascii(cleaned)


def test_defect_optional_person_fields_of_invisible_characters_are_empty(bare_session):
    for field in ("phone", "department", "role_title"):
        for text in ("\u200b", "\u200f\u200f", "\ufeff"):
            try:
                pid = p.create_person(bare_session, f"אדם {field}{ord(text[0])}", **{field: text})
            except ValidationError:
                continue
            assert p.get_person(bare_session.conn, pid)[field] is None, (field, ascii(text))


def test_defect_search_ignores_bidi_marks_pasted_into_the_query(bare_session):
    """The person page shows e-mails LTR-isolated; text copied from it must still find the person."""
    s = bare_session
    pid = p.create_person(s, "דנה לוי", email="dana@example.org")
    for query in ("\u2066dana@example.org\u2069", "dana@example.org\u200f", "\u200fדנה", "\u2067דנה לוי\u2069"):
        assert [r["id"] for r in p.list_people(s.conn, query=query)] == [pid], ascii(query)


@pytest.mark.parametrize("control", ["\x00", "\x07", "\x08", "\x0b", "\x0c", "\x1b", "\x1f", "\x7f"])
def test_defect_person_notes_reject_control_characters_that_no_office_export_can_hold(bare_session, control):
    """Names and one-line fields already refuse control characters; notes keep \\n and \\t but nothing else.

    NUL/BEL/ESC... are illegal in XML 1.0, so a note holding one would make the later XLSX/DOCX export fail.
    """
    refuse("invalid_value", p.create_person, bare_session, "אדם", notes=f"שורה{control}שנייה")
    pid = p.create_person(bare_session, "אדם אחר", notes="שורה\nשנייה\tעם טאב")
    refuse("invalid_value", p.update_person, bare_session, pid, {"notes": f"x{control}y"})
    assert p.get_person(bare_session.conn, pid)["notes"] == "שורה\nשנייה\tעם טאב"


@pytest.mark.parametrize("kind", KIND_NAMES)
def test_defect_lone_surrogates_are_a_validation_error_not_a_crash(bare_session, kind):
    """A lone surrogate (broken clipboard / file name text) must not escape as UnicodeEncodeError."""
    create = creators(bare_session)[kind]
    before = count(bare_session.conn, "audit_log")
    refuse(("invalid_value", "required"), create, "ab\ud800cd")
    assert count(bare_session.conn, "audit_log") == before
    assert not bare_session.conn.in_transaction


def test_defect_lone_surrogate_in_a_person_note_is_a_validation_error(bare_session):
    refuse("invalid_value", p.create_person, bare_session, "אדם", notes="x\udc80y")
    pid = p.create_person(bare_session, "אדם אחר")
    refuse("invalid_value", p.update_person, bare_session, pid, {"notes": "\ud800"})
    assert not bare_session.conn.in_transaction


@pytest.mark.parametrize(
    "bad",
    [["a"], [None], ["1", "x"], 5, None, [[1]]],
    ids=["letter", "none-item", "mixed", "not-iterable", "none", "nested"],
)
def test_defect_reorder_with_garbage_ids_is_a_validation_error(bare_session, bad):
    s = bare_session
    c.create_category(s, "א")
    c.create_priority(s, "דחוף")
    c.create_status_label(s, "בעבודה", "in_progress")
    c.create_subject(s, "נושא")
    calls = [
        lambda: c.reorder_categories(s, bad),
        lambda: c.reorder_priorities(s, bad),
        lambda: c.reorder_status_labels(s, bad),
        lambda: c.reorder_subjects(s, None, bad),
    ]
    for call in calls:
        refuse("invalid_value", call)
        assert not s.conn.in_transaction


# ================================================================================================ read-only: byte for byte


def _public_mutators():
    for module in (c, p):
        for name, fn in inspect.getmembers(module, inspect.isfunction):
            if fn.__module__ != module.__name__ or name.startswith("_"):
                continue
            params = list(inspect.signature(fn).parameters)
            if params and params[0] == "session":
                yield module.__name__.rsplit(".", 1)[-1] + "." + name, fn


_ARGS = {
    "name": "שם",
    "display_name": "שם",
    "semantic": "in_progress",
    "direction": "up",
    "ordered_ids": [1],
    "changes": {"name": "שם"},
    "prefs": {},
    "new_parent_id": None,
    "parent_id": None,
}


def _args_for(fn, session):
    args = []
    for name, param in inspect.signature(fn).parameters.items():
        if param.kind is not inspect.Parameter.POSITIONAL_OR_KEYWORD:
            break  # keyword-only options
        if name == "session":
            args.append(session)
        elif name in _ARGS:
            args.append(_ARGS[name])
        elif name.endswith("_id"):
            args.append(1)
        else:
            raise AssertionError(f"teach _args_for about parameter {name!r} of {fn.__name__}")
    return args


def test_the_mutator_discovery_is_not_empty():
    names = {name for name, _ in _public_mutators()}
    assert len(names) >= 36, sorted(names)


def test_read_only_session_is_untouched_byte_for_byte_by_every_mutator(ro_session):
    path = Path(ro_session.path)
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    siblings_before = sorted(x.name for x in path.parent.iterdir())
    audit_before = count(ro_session.conn, "audit_log")
    for name, fn in _public_mutators():
        with pytest.raises(ReadOnlyWorkspace):
            fn(*_args_for(fn, ro_session))
        assert not ro_session.conn.in_transaction, name
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before
    assert sorted(x.name for x in path.parent.iterdir()) == siblings_before  # no journal, lock or backup file
    assert count(ro_session.conn, "audit_log") == audit_before


def test_read_only_reads_return_data_and_never_raise(ro_session):
    conn = ro_session.conn
    c.list_categories(conn, True)
    c.list_tags(conn, True)
    c.list_priorities(conn, True)
    c.list_status_labels(conn, True)
    c.list_subjects(conn, True)
    c.subject_tree(conn, True)
    p.list_people(conn, True, "x")
    assert c.get_category(conn, 999) is None and p.get_person(conn, 999) is None
    refuse("entity_not_found", c.ensure_active, conn, "category", 999)
    refuse("entity_not_found", p.ensure_active_person, conn, 999)


# ================================================================================================ failures leave nothing


def test_refused_calls_leave_no_audit_row_no_row_and_no_open_transaction(bare_session):
    s = bare_session
    conn = s.conn
    cat = c.create_category(s, "רכש")
    tag = c.create_tag(s, "דחוף")
    sub = c.create_subject(s, "שורש")
    child = c.create_subject(s, "ילד", parent_id=sub)
    pri = c.create_priority(s, "גבוהה")
    base = c.create_status_label(s, "בעבודה", "in_progress")
    pid = p.create_person(s, "דנה", email="d@example.org")
    snapshot = {
        t_: conn.execute("SELECT * FROM " + t_ + " ORDER BY id").fetchall()
        for t_ in ("category", "tag", "subject", "priority_level", "status_label", "person")
    }
    audits = count(conn, "audit_log")
    calls = [
        lambda: c.create_category(s, "רָכֶשׁ"),
        lambda: c.create_category(s, "x", color="red"),
        lambda: c.update_category(s, cat, {"name": "  "}),
        lambda: c.update_category(s, 999, {"name": "x"}),
        lambda: c.create_tag(s, "דחוף "),
        lambda: c.create_subject(s, "ילד", parent_id=sub),
        lambda: c.create_subject(s, "x", parent_id=999),
        lambda: c.reparent_subject(s, sub, child),
        lambda: c.reparent_subject(s, sub, sub),
        lambda: c.create_priority(s, "x", rank=5),
        lambda: c.create_priority(s, "x", rank=0),
        lambda: c.move_priority(s, pri, "sideways"),
        lambda: c.archive_status_label(s, base),
        lambda: c.update_status_label(s, base, {"semantic": "blocked"}),
        lambda: c.create_status_label(s, "x", "nonsense"),
        lambda: c.set_default_status_label(s, 999),
        lambda: c.reorder_categories(s, [cat, cat]),
        lambda: c.reorder_categories(s, []),
        lambda: p.create_person(s, "דנה", email="D@example.org"),
        lambda: p.create_person(s, "x", email="nope"),
        lambda: p.update_person(s, pid, {"email": "bad"}),
        lambda: p.set_notification_prefs(s, pid, {"events": {"assignment": 1}}),
        lambda: p.set_notification_prefs(s, pid, {"channels": {"fax": True}}),
        lambda: p.delete_person(s, 999),
    ]
    for call in calls:
        with pytest.raises(ValidationError):
            call()
        assert not conn.in_transaction
    assert count(conn, "audit_log") == audits
    for table, rows in snapshot.items():
        assert conn.execute("SELECT * FROM " + table + " ORDER BY id").fetchall() == rows, table
    assert tag and pid


def test_unknown_field_names_are_a_programming_error_and_change_nothing(bare_session):
    s = bare_session
    cat = c.create_category(s, "רכש")
    pid = p.create_person(s, "דנה")
    audits = count(s.conn, "audit_log")
    for bad in ({"id": 5}, {"uid": "x"}, {"archived_at": None}, {"sort_order": 9}, {"name_norm": "x"}):
        with pytest.raises(ValueError):
            c.update_category(s, cat, bad)
    for bad in ({"id": 5}, {"uid": "x"}, {"archived_at": None}, {"notify_json": "{}"}, {"name_norm": "x"}):
        with pytest.raises(ValueError):
            p.update_person(s, pid, bad)
    assert count(s.conn, "audit_log") == audits


def test_an_outer_transaction_that_fails_takes_every_service_write_with_it(bare_session):
    s = bare_session
    conn = s.conn
    base_audits = count(conn, "audit_log")
    with pytest.raises(Boom), tx(conn):
        sub = c.create_subject(s, "שורש")
        c.create_subject(s, "ילד", parent_id=sub)
        c.create_priority(s, "גבוהה")
        c.create_priority(s, "דחופה", rank=1)
        c.create_status_label(s, "בעבודה", "in_progress")
        c.create_status_label(s, "בעבודה 2", "in_progress", is_default=True)
        p.create_person(s, "דנה")
        raise Boom
    for table in ("subject", "priority_level", "status_label", "person"):
        assert count(conn, table) == 0, table
    assert count(conn, "audit_log") == base_audits


def test_a_refusal_inside_an_outer_transaction_rolls_back_only_that_call(bare_session):
    s = bare_session
    conn = s.conn
    with tx(conn):
        c.create_category(s, "א")
        with pytest.raises(ValidationError):
            c.create_category(s, "א")  # duplicate: refused, outer work survives
        c.create_category(s, "ב")
        pid = p.create_person(s, "דנה")
        with pytest.raises(ValidationError):
            p.update_person(s, pid, {"email": "bad"})
    assert [r["name"] for r in c.list_categories(conn)] == ["א", "ב"]
    assert p.get_person(conn, pid)["email"] is None


# ================================================================================================ unicode equivalence


@pytest.mark.parametrize("kind", ["category", "tag", "priority", "status_label", "subject", "person"])
def test_names_equal_after_unicode_folding_are_duplicates(bare_session, kind):
    create = creators(bare_session)[kind]
    pairs = [
        ("Café", "Cafe\u0301"),  # composed vs decomposed
        ("Straße", "STRASSE"),
        ("İstanbul", "istanbul"),
        ("ＡＢＣ", "abc"),  # full-width forms
        ("שׁלום", "שלומ"),  # shin dot + final mem
        ("ﬁle", "FILE"),  # ligature
    ]
    for first, second in pairs:
        create(first)
        refuse("duplicate_name", create, second)


@pytest.mark.parametrize("kind", KIND_NAMES)
def test_special_characters_in_names_are_stored_literally(bare_session, kind):
    create = creators(bare_session)[kind]
    names = ["100% מוכן", "a_b", "O'Brien", '"; DROP TABLE person; --', "<b>x</b>", "=SUM(A1)", "\\n", "א״ב", "😀 רכש"]
    ids = [create(n) for n in names]
    assert len(set(ids)) == len(names)
    table = {"priority": "priority_level", "person": "person"}.get(kind, kind)
    column = "display_name" if kind == "person" else "name"
    stored = [
        conn_row[0]
        for conn_row in bare_session.conn.execute(f"SELECT {column} FROM {table} ORDER BY id").fetchall()  # noqa: S608
    ]
    assert stored == names


def test_name_boundary_is_counted_after_whitespace_collapse(bare_session):
    create = creators(bare_session)["category"]
    create(("א" * 59 + "   " + "ב" * 60) + "   ")  # 59 + 1 + 60 = 120 after collapsing
    refuse("too_long", create, "ג" * 60 + " " + "ד" * 60)  # 121
    refuse("required", create, "\u05b0\u05b4\u05bc")  # niqqud only


# ================================================================================================ people


def test_person_duplicate_rule_blocks_restore_and_rename_symmetrically(bare_session):
    s = bare_session
    a = p.create_person(s, "דנה לוי", email="d@example.org")
    p.archive_person(s, a)
    b = p.create_person(s, "דָּנָה לֵוִי", email="D@EXAMPLE.ORG")  # allowed: the first one is inactive
    refuse("duplicate_name", p.restore_person, s, a)
    assert p.get_person(s.conn, a)["archived_at"] is not None
    # resolving the clash through the archived row itself is allowed, then restore works
    assert p.update_person(s, a, {"email": "d2@example.org"}) is True
    p.restore_person(s, a)
    assert p.get_person(s.conn, a)["archived_at"] is None
    # now renaming b onto a's identity is refused
    refuse("duplicate_name", p.update_person, s, b, {"email": "d2@example.org"})
    assert p.get_person(s.conn, b)["email"] == "D@EXAMPLE.ORG"


def test_people_with_the_same_name_and_different_emails_are_distinct_but_ordered_deterministically(bare_session):
    s = bare_session
    ids = [p.create_person(s, "דוד כהן", email=f"d{i}@example.org") for i in range(4)]
    archived = p.create_person(s, "דוד כהן", email="old@example.org")
    p.archive_person(s, archived)
    assert [r["id"] for r in p.list_people(s.conn)] == ids
    assert [r["id"] for r in p.list_people(s.conn, include_archived=True)] == [*ids, archived]


def test_people_are_ordered_by_folded_name_not_by_code_point(bare_session):
    s = bare_session
    for name in ["בנימין", "אבי", "Zoe", "adam", "ADAM2", "אברהם"]:
        p.create_person(s, name)
    names = [r["display_name"] for r in p.list_people(s.conn)]
    assert names == ["adam", "ADAM2", "Zoe", "אבי", "אברהם", "בנימין"]


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("דנה", ["דנה לוי"]),
        ("דָּנָה", ["דנה לוי"]),  # niqqud in the query
        ("לוי דנה", ["דנה לוי"]),  # word order does not matter
        ("DANA@EXAMPLE", ["דנה לוי"]),  # e-mail, case-insensitive
        ("מעבדה", ["דנה לוי", "רון כהן"]),  # department
        ("חוקר", ["רון כהן"]),  # role
        ("כהנ", ["רון כהן"]),  # final nun folded
        ("דנה כהן", []),  # every word must match, in any field
        ("%", []),
        ("_", []),
        ("' OR 1=1 --", []),
        ("   ", ["דנה לוי", "רון כהן", "שירה"]),
        ("", ["דנה לוי", "רון כהן", "שירה"]),
        (None, ["דנה לוי", "רון כהן", "שירה"]),
        ("\u05b0", ["דנה לוי", "רון כהן", "שירה"]),  # a query of niqqud only filters nothing
    ],
)
def test_search_semantics(bare_session, query, expected):
    s = bare_session
    p.create_person(s, "דנה לוי", email="dana@example.org", department="מעבדה כימית")
    p.create_person(s, "רון כהן", department="מעבדה פיזיקלית", role_title="חוקר בכיר")
    p.create_person(s, "שירה")
    got = [r["display_name"] for r in p.list_people(s.conn, query=query)]
    assert sorted(got) == sorted(expected), (query, got)


def test_search_does_not_expose_private_notes_and_finds_archived_people_only_when_asked(bare_session):
    s = bare_session
    pid = p.create_person(s, "דנה", notes="סודי מאוד")
    p.archive_person(s, pid)
    assert p.list_people(s.conn, query="סודי") == []
    assert [r["id"] for r in p.list_people(s.conn, include_archived=True, query="דנה")] == [pid]
    assert p.list_people(s.conn, query="דנה") == []


@pytest.mark.parametrize(
    "stored",
    ['[]', 'null', '"text"', '5', '{"channels": []}', '{"channels": {"email": "yes", "fax": true}}', '{"events": null}',
     '{"channels": {"email": 1}}', '{"events": {"weekly_summary": true, "nonsense": true}, "extra": 1}', "{}"],
)
def test_odd_stored_notification_json_never_breaks_reads_or_the_next_write(bare_session, stored):
    s = bare_session
    pid = p.create_person(s, "דנה")
    s.conn.execute("PRAGMA ignore_check_constraints=ON")  # the schema now requires a JSON object; foreign files may hold anything
    try:
        s.conn.execute("UPDATE person SET notify_json = ? WHERE id = ?", (stored, pid))
    finally:
        s.conn.execute("PRAGMA ignore_check_constraints=OFF")
    row = p.get_person(s.conn, pid)
    prefs = p.notification_prefs(row)
    assert set(prefs) == {"channels", "events"}
    assert set(prefs["channels"]) == set(p.NOTIFY_CHANNELS) and set(prefs["events"]) == set(p.NOTIFY_EVENTS)
    assert all(isinstance(v, bool) for g in prefs.values() for v in g.values())
    merged = p.set_notification_prefs(s, pid, {"channels": {"email": True}})
    assert merged["channels"]["email"] is True
    stored_now = json.loads(p.get_person(s.conn, pid)["notify_json"])
    assert stored_now == merged  # the full, normalised set is what ends up stored


@pytest.mark.parametrize(
    "bad",
    [
        None, [], "channels", 5, {"channels": None}, {"channels": []}, {"channels": {"email": None}},
        {"channels": {"email": 1}}, {"channels": {"email": 0}}, {"channels": {"email": "true"}},
        {"channels": {"sms": True}}, {"events": {"assignment": True, "nope": True}}, {"other": {}},
        {"channels": {"email": True}, "events": {"assignment": "x"}},  # the valid half must not be applied
    ],
)
def test_invalid_notification_updates_are_refused_whole(bare_session, bad):
    s = bare_session
    pid = p.create_person(s, "דנה")
    before = p.get_person(s.conn, pid)["notify_json"]
    audits = count(s.conn, "audit_log")
    refuse("invalid_notify", p.set_notification_prefs, s, pid, bad)
    assert p.get_person(s.conn, pid)["notify_json"] == before
    assert count(s.conn, "audit_log") == audits


def test_notification_defaults_cannot_be_corrupted_through_returned_values(bare_session):
    s = bare_session
    pid = p.create_person(s, "דנה")
    prefs = p.notification_prefs(p.get_person(s.conn, pid))
    prefs["channels"]["email"] = True
    prefs["events"].clear()
    assert p.default_notification_prefs()["channels"]["email"] is False
    assert len(p.default_notification_prefs()["events"]) == len(p.NOTIFY_EVENTS)
    returned = p.set_notification_prefs(s, pid, {"events": {"weekly_summary": True}})
    returned["events"]["assignment"] = False
    assert p.notification_prefs(p.get_person(s.conn, pid))["events"]["assignment"] is True


def test_notification_changes_are_audited_once_and_noop_changes_are_silent(bare_session):
    s = bare_session
    pid = p.create_person(s, "דנה")
    p.set_notification_prefs(s, pid, {"channels": {"windows": True}})
    p.set_notification_prefs(s, pid, {"channels": {"windows": True}})
    p.set_notification_prefs(s, pid, {})
    assert ops(s.conn, "person", pid) == ["person_created", "person_notifications_updated"]


@pytest.mark.parametrize(
    ("email", "valid"),
    [
        ("a@b.co", True),
        ("a@b.c", True),
        ("  a@b.co  ", True),
        ("a@b.co\n", True),
        ("a@b.co\nBcc: x@y.co", False),  # header injection
        ("a@b.co\r\nBcc: x@y.co", False),
        ("a@b.co;x@y.co", False),
        ("a@b.co x@y.co", False),
        ("a b@c.co", False),
        ("a\tb@c.co", False),
        ("a\u00a0b@c.co", False),  # non-breaking space inside
        ("a\u2003b@c.co", False),  # em space inside
        ("a＠b.co", False),  # full-width at sign
        ("a@b.co.", False),
        ("a@.b.co", False),
        ("a@b..co", False),
        ("@b.co", False),
        ("a@", False),
        ("a@@b.co", False),
        ("a@b@c.co", False),
        ("a@b", False),
        ("", None),
        ("   ", None),
        (None, None),
    ],
)
def test_email_validation_table(email, valid):
    if valid is None:
        assert p.clean_email(email) is None
    elif valid:
        assert p.clean_email(email) == email.strip()
    else:
        refuse("invalid_email", p.clean_email, email)


def test_email_limits_are_exact():
    local = "a" * p.EMAIL_LOCAL_MAX
    assert p.clean_email(local + "@example.org") == local + "@example.org"
    refuse("invalid_email", p.clean_email, local + "a@example.org")
    domain = ".".join(["b" * 60] * 3) + ".org"
    ok = "a@" + domain
    assert len(ok) <= p.EMAIL_MAX
    assert p.clean_email(ok) == ok
    longest = "a@" + ".".join(["b" * 61] * 5)
    assert len(longest) > p.EMAIL_MAX
    refuse("too_long", p.clean_email, longest)


def test_person_references_model_check_on_random_memberships(bare_session):
    s = bare_session
    conn = s.conn
    rnd = random.Random(5)
    pid = p.create_person(s, "דנה")
    others = [p.create_person(s, f"אחר {i}") for i in range(3)]
    projects = [new_project(s, f"פרויקט {i}") for i in range(6)]
    tasks = [new_task(s, f"משימה {i}", project_id=rnd.choice(projects)) for i in range(8)]
    expected_projects: dict[int, set[str]] = {}
    expected_tasks: dict[int, set[str]] = {}
    for proj in projects:
        for role in rnd.sample(["participant", "reviewer", "observer"], rnd.randint(0, 3)):
            member(conn, "project_member", proj, pid, role)
            expected_projects.setdefault(proj, set()).add(role)
        if rnd.random() < 0.4:
            member(conn, "project_member", proj, pid, "leader")
            expected_projects.setdefault(proj, set()).add("leader")
        else:
            member(conn, "project_member", proj, rnd.choice(others), "leader")
    for task in tasks:
        for role in rnd.sample(["collaborator", "reviewer", "observer"], rnd.randint(0, 3)):
            member(conn, "task_member", task, pid, role)
            expected_tasks.setdefault(task, set()).add(role)
        if rnd.random() < 0.4:
            member(conn, "task_member", task, pid, "owner")
            expected_tasks.setdefault(task, set()).add("owner")
    archived_projects = set(rnd.sample(projects, 2))
    archived_tasks = set(rnd.sample(tasks, 3))
    for proj in archived_projects:
        store.update(s, "project", proj, {"archived_at": store.now()}, kind="project")
    for task in archived_tasks:
        store.update(s, "task", task, {"archived_at": store.now()}, kind="task")

    for include_archived in (True, False):
        refs = p.person_references(conn, pid, include_archived=include_archived)
        live_p = {k: v for k, v in expected_projects.items() if include_archived or k not in archived_projects}
        live_t = {k: v for k, v in expected_tasks.items() if include_archived or k not in archived_tasks}
        assert refs.projects_total == len(live_p)
        assert refs.projects_led == sum("leader" in v for v in live_p.values())
        assert refs.tasks_total == len(live_t)
        assert refs.tasks_owned == sum("owner" in v for v in live_t.values())
        for role in ("leader", "participant", "reviewer", "observer"):
            assert refs.project_roles[role] == sum(role in v for v in live_p.values()), role
        for role in ("owner", "collaborator", "reviewer", "observer"):
            assert refs.task_roles[role] == sum(role in v for v in live_t.values()), role
        assert refs.projects_led + refs.projects_involved == refs.projects_total
        assert refs.tasks_owned + refs.tasks_involved == refs.tasks_total


def test_deleting_a_person_is_refused_when_only_archived_work_remains_and_allowed_after_it_is_gone(bare_session):
    s = bare_session
    conn = s.conn
    pid = p.create_person(s, "דנה")
    proj = new_project(s, "ישן")
    member(conn, "project_member", proj, pid, "observer")
    store.update(s, "project", proj, {"archived_at": store.now()}, kind="project")
    p.archive_person(s, pid)
    refuse("in_use", p.delete_person, s, pid)
    conn.execute("DELETE FROM project_member WHERE person_id = ?", (pid,))
    p.delete_person(s, pid)
    assert p.get_person(conn, pid) is None
    refuse("entity_not_found", p.delete_person, s, pid)
    refuse("entity_not_found", p.archive_person, s, pid)
    refuse("entity_not_found", p.restore_person, s, pid)


def test_an_inactive_person_keeps_every_reference_and_is_refused_only_for_new_assignments(bare_session):
    s = bare_session
    conn = s.conn
    pid = p.create_person(s, "דנה")
    proj = new_project(s, "פרויקט")
    task = new_task(s, "משימה", project_id=proj)
    member(conn, "project_member", proj, pid, "leader")
    member(conn, "task_member", task, pid, "owner")
    before = p.person_references(conn, pid)
    p.archive_person(s, pid)
    assert p.person_references(conn, pid) == before
    refuse("archived_ref", p.ensure_active_person, conn, pid)
    refuse("archived_ref", c.ensure_active, conn, "person", pid)
    c.check_assignment(conn, "person", pid, pid)  # keeping the same person on an existing record is fine
    refuse("archived_ref", c.check_assignment, conn, "person", pid, None)
    p.restore_person(s, pid)
    assert p.ensure_active_person(conn, pid)["id"] == pid


def test_person_audit_trail_is_complete_and_in_order(bare_session):
    s = bare_session
    pid = p.create_person(s, "דנה")
    p.update_person(s, pid, {"phone": "050"})
    p.update_person(s, pid, {"phone": "050"})  # no-op
    p.set_notification_prefs(s, pid, {"channels": {"email": True}})
    p.archive_person(s, pid)
    p.archive_person(s, pid)  # idempotent
    p.restore_person(s, pid)
    p.restore_person(s, pid)
    p.delete_person(s, pid)
    assert ops(s.conn, "person", pid) == [
        "person_created", "person_updated", "person_notifications_updated", "person_archived", "person_restored",
        "person_deleted",
    ]


# ================================================================================================ categories / tags


def test_category_order_survives_a_hostile_sequence_and_stays_deterministic(bare_session):
    s = bare_session
    ids = [c.create_category(s, f"קטגוריה {i}") for i in range(6)]
    c.archive_category(s, ids[1])
    c.archive_category(s, ids[4])
    assert [r["id"] for r in c.list_categories(s.conn)] == [ids[0], ids[2], ids[3], ids[5]]
    assert c.move_category(s, ids[5], c.UP) is True
    assert c.move_category(s, ids[5], c.UP) is True
    assert c.move_category(s, ids[5], c.UP) is True
    assert c.move_category(s, ids[5], c.UP) is False  # boundary: no audit row, no change
    assert [r["id"] for r in c.list_categories(s.conn)] == [ids[5], ids[0], ids[2], ids[3]]
    c.restore_category(s, ids[1])
    listed = [r["id"] for r in c.list_categories(s.conn, include_archived=True)]
    assert listed[-1] == ids[4]  # the only archived one is last
    assert sorted(listed) == sorted(ids)
    # listing twice is stable
    assert listed == [r["id"] for r in c.list_categories(s.conn, include_archived=True)]


def test_moving_a_category_audits_what_changed_and_boundaries_write_nothing(bare_session):
    s = bare_session
    ids = [c.create_category(s, f"ק{i}") for i in range(4)]
    before = count(s.conn, "audit_log")
    assert c.move_category(s, ids[2], c.UP)
    assert count(s.conn, "audit_log") > before
    before = count(s.conn, "audit_log")
    assert c.move_category(s, ids[0], c.UP) is False
    assert count(s.conn, "audit_log") == before
    c.reorder_categories(s, [r["id"] for r in c.list_categories(s.conn)])  # same order again
    assert count(s.conn, "audit_log") == before


def test_tags_have_no_manual_order_and_archived_names_can_be_reused(bare_session):
    s = bare_session
    a = c.create_tag(s, "דחוף")
    c.archive_tag(s, a)
    b = c.create_tag(s, "דחוף")
    refuse("duplicate_name", c.restore_tag, s, a)
    c.update_tag(s, a, {"name": "דחוף (ישן)"})
    c.restore_tag(s, a)
    assert {r["id"] for r in c.list_tags(s.conn)} == {a, b}
    assert not hasattr(c, "move_tag") and not hasattr(c, "reorder_tags")


def test_colors_are_validated_normalised_and_clearable_on_every_colored_kind(bare_session):
    s = bare_session
    cat = c.create_category(s, "א", color="#AbCdEf")
    tag = c.create_tag(s, "ב", color="#000000")
    pri = c.create_priority(s, "ג", color="#FFFFFF")
    lab = c.create_status_label(s, "ד", "in_progress", color="#123456")
    assert c.get_category(s.conn, cat)["color"] == "#abcdef"
    assert c.get_tag(s.conn, tag)["color"] == "#000000"
    assert c.get_priority(s.conn, pri)["color"] == "#ffffff"
    bad_colors = ["#abc", "abcdef", "#abcdeg", "#abcdef0", "red", "#ab cdef", "#ＡＢＣＤＥＦ",
                  "rgb(1,2,3)"]
    for index, bad in enumerate(bad_colors):
        refuse("invalid_color", c.create_category, s, f"x{index}", color=bad)
        refuse("invalid_color", c.update_tag, s, tag, {"color": bad})
    assert c.update_category(s, cat, {"color": ""}) is True
    assert c.get_category(s.conn, cat)["color"] is None
    assert c.update_category(s, cat, {"color": None}) is False
    assert lab


# ================================================================================================ subjects


def _chain(session, depth, prefix="נ"):
    ids = []
    for level in range(depth):
        ids.append(c.create_subject(session, f"{prefix}{level}", parent_id=ids[-1] if ids else None))
    return ids


def test_depth_limit_is_exact_on_create_and_on_reparent_of_whole_subtrees(bare_session):
    s = bare_session
    limit = c.MAX_SUBJECT_DEPTH
    chain = _chain(s, limit)
    assert c.subject_depth(s.conn, chain[-1]) == limit
    err = refuse("subject_too_deep", c.create_subject, s, "עמוק מדי", parent_id=chain[-1])
    assert err.params["limit"] == limit
    assert str(limit) in err.user_message()
    # a 3-level subtree can go under a depth-3 node (3 + 3 = 6) but not under a depth-4 node
    sub = _chain(s, 3, prefix="ת")
    refuse("subject_too_deep", c.reparent_subject, s, sub[0], chain[3])
    assert c.reparent_subject(s, sub[0], chain[2]) is True
    assert c.subject_depth(s.conn, sub[-1]) == limit
    assert c.subject_path(s.conn, sub[-1]) == ("נ0", "נ1", "נ2", "ת0", "ת1", "ת2")
    # archived descendants count towards the height of the moved subtree
    deep_archived = c.create_subject(s, "ארכיוני")
    c.create_subject(s, "ארכיוני ילד", parent_id=deep_archived)
    c.archive_subject(s, deep_archived)
    assert c.reparent_subject(s, deep_archived, chain[3]) is True  # 4 + 2 = 6 fits
    refuse("subject_too_deep", c.reparent_subject, s, deep_archived, chain[4])  # 5 + 2 = 7


def test_cycles_are_refused_through_active_and_archived_paths(bare_session):
    s = bare_session
    a, b, cc = _chain(s, 3)
    for target in (a, b, cc):
        refuse("cycle", c.reparent_subject, s, a, target)
    refuse("cycle", c.reparent_subject, s, b, cc)
    # archived descendant as the new parent is refused (archived_ref or cycle, never accepted)
    c.archive_subject(s, cc)
    refuse(("archived_ref", "cycle"), c.reparent_subject, s, a, cc)
    assert c.subject_path(s.conn, cc) == ("נ0", "נ1", "נ2")
    assert s.conn.execute("SELECT parent_id FROM subject WHERE id = ?", (a,)).fetchone()[0] is None


def test_the_database_trigger_is_the_safety_net_for_cycles(bare_session):
    s = bare_session
    a, b = _chain(s, 2)
    with pytest.raises(sqlite3.IntegrityError):
        s.conn.execute("UPDATE subject SET parent_id = ? WHERE id = ?", (b, a))
    with pytest.raises(sqlite3.IntegrityError):
        s.conn.execute("UPDATE subject SET parent_id = id WHERE id = ?", (a,))


def test_archive_cascade_restore_and_rescue_flow(bare_session):
    s = bare_session
    root, mid, leaf = _chain(s, 3)
    sibling = c.create_subject(s, "אח", parent_id=root)
    c.archive_subject(s, mid)
    assert "subject_archived" in ops(s.conn, "subject", mid) and "subject_archived" in ops(s.conn, "subject", leaf)
    assert ops(s.conn, "subject", root) == ["subject_created"]
    assert [n.id for n in c.list_subjects(s.conn)] == [root, sibling]
    assert [n.id for n in c.list_subjects(s.conn, include_archived=True)] == [root, mid, leaf, sibling]
    refuse("archived_ref", c.restore_subject, s, leaf)  # parent still archived
    c.restore_subject(s, mid)
    assert [n.id for n in c.list_subjects(s.conn)] == [root, mid, sibling]
    c.restore_subject(s, leaf)
    # the same flow from the root
    c.archive_subject(s, root)
    assert c.list_subjects(s.conn) == []
    refuse("archived_ref", c.create_subject, s, "חדש", parent_id=root)
    # rescue a branch: move the archived middle node to the root, then restore it without its old parent
    assert c.reparent_subject(s, mid, None) is True
    c.restore_subject(s, mid)
    assert [n.id for n in c.subject_tree(s.conn)] == [mid]
    assert c.subject_tree(s.conn)[0].children == ()  # the leaf is still archived
    c.restore_subject(s, leaf)
    assert [(n.id, n.depth) for n in c.list_subjects(s.conn)] == [(mid, 1), (leaf, 2)]


def test_subject_names_are_unique_per_parent_across_every_operation(bare_session):
    s = bare_session
    a = c.create_subject(s, "א")
    b = c.create_subject(s, "ב")
    a_x = c.create_subject(s, "משותף", parent_id=a)
    b_x = c.create_subject(s, "משותף", parent_id=b)  # same name, other parent: fine
    refuse("duplicate_name", c.reparent_subject, s, b_x, a)
    refuse("duplicate_name", c.create_subject, s, "מְשׁוּתָּף", parent_id=a)
    c.update_subject(s, b_x, {"name": "אחר"})
    assert c.reparent_subject(s, b_x, a) is True
    refuse("duplicate_name", c.update_subject, s, b_x, {"name": "משותף"})
    root_clash = c.create_subject(s, "משותף")
    refuse("duplicate_name", c.reparent_subject, s, root_clash, a)
    refuse("duplicate_name", c.reparent_subject, s, a_x, None)  # the new root "משותף" is in the way
    assert {n.name for n in c.subject_tree(s.conn)} >= {"א", "ב", "משותף"}


def test_subject_paths_render_archived_ancestors_and_unknown_ids_fail_cleanly(bare_session):
    s = bare_session
    a, b = _chain(s, 2)
    c.archive_subject(s, a)
    assert c.subject_path(s.conn, b) == ("נ0", "נ1")
    assert c.subject_path_text(s.conn, b) == c.PATH_SEPARATOR.join(("נ0", "נ1"))
    refuse("entity_not_found", c.subject_path, s.conn, 12345)
    refuse("entity_not_found", c.subject_depth, s.conn, 12345)


def test_subject_tree_nodes_are_immutable_and_consistent(bare_session):
    s = bare_session
    root, mid, leaf = _chain(s, 3)
    (node,) = c.subject_tree(s.conn)
    with pytest.raises(AttributeError):
        node.name = "x"  # type: ignore[misc]
    assert node.children[0].children[0].path == ("נ0", "נ1", "נ2")
    assert node.children[0].children[0].depth == 3 and node.depth == 1
    flat = c.list_subjects(s.conn)
    assert [n.id for n in flat] == [root, mid, leaf]
    assert node.uid and node.parent_id is None and node.children[0].parent_id == root


def test_move_and_reorder_subjects_stay_inside_their_parent(bare_session):
    s = bare_session
    root = c.create_subject(s, "שורש")
    kids = [c.create_subject(s, f"ילד {i}", parent_id=root) for i in range(3)]
    other = c.create_subject(s, "אחר")
    other_kids = [c.create_subject(s, f"זר {i}", parent_id=other) for i in range(2)]
    assert c.move_subject(s, kids[2], c.UP) is True
    assert [n.id for n in c.subject_tree(s.conn)[0].children] == [kids[0], kids[2], kids[1]]
    assert [n.id for n in c.subject_tree(s.conn)[1].children] == other_kids  # untouched
    refuse("invalid_value", c.reorder_subjects, s, root, [*kids, other_kids[0]])
    refuse("invalid_value", c.reorder_subjects, s, other, kids)
    refuse("invalid_value", c.reorder_subjects, s, root, kids[:2])
    refuse("entity_not_found", c.reorder_subjects, s, 9999, [])
    c.reorder_subjects(s, root, list(reversed(kids)))
    assert [n.id for n in c.subject_tree(s.conn)[0].children] == list(reversed(kids))
    c.reorder_subjects(s, None, [other, root])
    assert [n.id for n in c.subject_tree(s.conn)] == [other, root]


def test_random_subject_operations_keep_the_tree_valid(bare_session):
    s = bare_session
    conn = s.conn
    rnd = random.Random(2024)
    names = ["א", "ב", "ג", "ד", "ה", "a", "b"]
    ids: list[int] = []
    seen_codes: set[str] = set()

    def invariants():
        rows = {r["id"]: r for r in conn.execute("SELECT * FROM subject")}
        live = set()
        for r in rows.values():
            depth, cur = 1, r
            while cur["parent_id"] is not None:
                cur = rows[cur["parent_id"]]
                depth += 1
            assert depth <= c.MAX_SUBJECT_DEPTH
            if r["archived_at"] is None:
                if r["parent_id"] is not None:
                    assert rows[r["parent_id"]]["archived_at"] is None, "live subject under an archived parent"
                key = (r["parent_id"], r["name_norm"])
                assert key not in live, "duplicate live sibling name"
                live.add(key)
        flat = c.list_subjects(conn, include_archived=True)
        assert sorted(n.id for n in flat) == sorted(rows)
        visible = {n.id for n in c.list_subjects(conn)}
        assert visible == {i for i, r in rows.items() if r["archived_at"] is None}

    for _ in range(700):
        op = rnd.choice(["create", "create", "reparent", "archive", "restore", "rename", "move", "reorder"])
        try:
            if op == "create":
                ids.append(c.create_subject(s, rnd.choice(names), parent_id=rnd.choice([None, *ids]) if ids else None))
            elif ids and op == "reparent":
                c.reparent_subject(s, rnd.choice(ids), rnd.choice([None, *ids]))
            elif ids and op == "archive":
                c.archive_subject(s, rnd.choice(ids))
            elif ids and op == "restore":
                c.restore_subject(s, rnd.choice(ids))
            elif ids and op == "rename":
                c.update_subject(s, rnd.choice(ids), {"name": rnd.choice(names)})
            elif ids and op == "move":
                c.move_subject(s, rnd.choice(ids), rnd.choice([c.UP, c.DOWN]))
            elif ids and op == "reorder":
                parent = rnd.choice([None, *ids])
                active = [r[0] for r in conn.execute(
                    "SELECT id FROM subject WHERE archived_at IS NULL AND COALESCE(parent_id, 0) = ?", (parent or 0,))]
                rnd.shuffle(active)
                c.reorder_subjects(s, parent, active)
        except ValidationError as err:
            seen_codes.add(err.code)
        invariants()
    assert {"duplicate_name", "archived_ref"} <= seen_codes


# ================================================================================================ priorities


def _ranks(conn):
    return [(r["name"], r["rank"]) for r in c.list_priorities(conn)]


def test_priority_ranks_stay_contiguous_for_data_the_service_did_not_write(bare_session):
    s = bare_session
    conn = s.conn
    raw_priority(conn, "ב", 7)
    raw_priority(conn, "א", 7)  # tie
    raw_priority(conn, "ג", 20)
    new = c.create_priority(s, "חדשה")  # appended
    assert [r for _, r in _ranks(conn)] == [1, 2, 3, 4]
    assert c.get_priority(conn, new)["rank"] == 4
    assert [n for n, _ in _ranks(conn)] == ["א", "ב", "ג", "חדשה"]  # ties by name


def test_priority_move_up_means_more_urgent_and_is_bounded(bare_session):
    s = bare_session
    low = c.create_priority(s, "נמוכה")
    mid = c.create_priority(s, "בינונית")
    high = c.create_priority(s, "גבוהה")
    assert c.move_priority(s, high, c.UP) and c.move_priority(s, high, c.UP)
    assert c.move_priority(s, high, c.UP) is False
    assert _ranks(s.conn) == [("גבוהה", 1), ("נמוכה", 2), ("בינונית", 3)]
    assert c.move_priority(s, high, c.DOWN)
    assert c.move_priority(s, mid, c.DOWN) is False
    assert [r["id"] for r in c.list_priorities(s.conn)] == [low, high, mid]


def test_priority_restore_rank_rules(bare_session):
    s = bare_session
    ids = [c.create_priority(s, f"עדיפות {i}") for i in range(5)]
    c.archive_priority(s, ids[1])
    c.archive_priority(s, ids[3])
    assert [r for _, r in _ranks(s.conn)] == [1, 2, 3]
    c.restore_priority(s, ids[3])  # remembered rank 3 after the first archive shifted... must be clamped/valid
    assert [r for _, r in _ranks(s.conn)] == [1, 2, 3, 4]
    c.restore_priority(s, ids[1])
    assert [r for _, r in _ranks(s.conn)] == [1, 2, 3, 4, 5]
    assert {r["id"] for r in c.list_priorities(s.conn)} == set(ids)
    # restoring into an emptied list
    for i in ids:
        c.archive_priority(s, i)
    assert c.list_priorities(s.conn) == []
    c.restore_priority(s, ids[4])
    assert _ranks(s.conn)[0][1] == 1


def test_priority_creation_at_every_rank_keeps_the_others_in_order(bare_session):
    s = bare_session
    base = [c.create_priority(s, f"בסיס {i}") for i in range(3)]
    new = c.create_priority(s, "ראשונה", rank=1)
    mid = c.create_priority(s, "אמצעית", rank=3)
    last = c.create_priority(s, "אחרונה", rank=6)
    assert [r["id"] for r in c.list_priorities(s.conn)] == [new, base[0], mid, base[1], base[2], last]
    assert [r["rank"] for r in c.list_priorities(s.conn)] == [1, 2, 3, 4, 5, 6]
    for bad in (0, -1, 8, 100, 2.0, "2", True, False):
        refuse("invalid_value", c.create_priority, s, f"x{bad!r}", rank=bad)
    assert count(s.conn, "priority_level") == 6


def test_random_priority_operations_keep_ranks_contiguous_and_names_unique(bare_session):
    s = bare_session
    conn = s.conn
    rnd = random.Random(99)
    ids: list[int] = []
    for step in range(500):
        op = rnd.choice(["create", "create", "archive", "restore", "move", "reorder", "rename"])
        try:
            if op == "create":
                active = len(c.list_priorities(conn))
                ids.append(c.create_priority(s, f"עדיפות {rnd.randint(0, 12)}", rank=rnd.choice([None, rnd.randint(1, active + 1)])))
            elif ids and op == "archive":
                c.archive_priority(s, rnd.choice(ids))
            elif ids and op == "restore":
                c.restore_priority(s, rnd.choice(ids))
            elif ids and op == "move":
                c.move_priority(s, rnd.choice(ids), rnd.choice([c.UP, c.DOWN]))
            elif ids and op == "rename":
                c.update_priority(s, rnd.choice(ids), {"name": f"עדיפות {rnd.randint(0, 12)}"})
            elif ids and op == "reorder":
                active = [r["id"] for r in c.list_priorities(conn)]
                rnd.shuffle(active)
                c.reorder_priorities(s, active)
        except ValidationError:
            pass
        live = c.list_priorities(conn)
        assert [r["rank"] for r in live] == list(range(1, len(live) + 1)), (step, op)
        assert len({r["name_norm"] for r in live}) == len(live)
        everything = c.list_priorities(conn, include_archived=True)
        assert [r["id"] for r in everything][: len(live)] == [r["id"] for r in live]


# ================================================================================================ status labels


def _defaults(conn):
    out = {}
    for state in STATES:
        active = [r for r in c.list_status_labels(conn, semantic=state)]
        defaults = [r["id"] for r in active if r["is_default"]]
        assert len(defaults) <= 1, (state, defaults)
        if active:
            assert len(defaults) == 1, (state, "no default among active labels")
            assert c.default_status_label(conn, state)["id"] == defaults[0]
        else:
            assert c.default_status_label(conn, state) is None
        out[state] = defaults[0] if defaults else None
    return out


def test_default_labels_follow_every_state_independently(bare_session):
    s = bare_session
    a = c.create_status_label(s, "א", "in_progress")
    b = c.create_status_label(s, "ב", "in_progress")
    x = c.create_status_label(s, "ג", "blocked")
    d = _defaults(s.conn)
    assert (d["in_progress"], d["blocked"], d["waiting"]) == (a, x, None)
    assert c.set_default_status_label(s, b) is True
    assert c.set_default_status_label(s, b) is False
    d = _defaults(s.conn)
    assert (d["in_progress"], d["blocked"]) == (b, x)
    c.archive_status_label(s, b)  # promotes a, leaves blocked alone
    d = _defaults(s.conn)
    assert (d["in_progress"], d["blocked"]) == (a, x)
    refuse("state_needs_label", c.archive_status_label, s, x)
    err = refuse("state_needs_label", c.archive_status_label, s, a)
    assert t("classification.state.in_progress") in err.user_message()
    assert [r["is_default"] for r in c.list_status_labels(s.conn, include_archived=True) if r["id"] == b] == [0]


def test_status_label_semantic_cannot_be_changed_by_any_service_call(bare_session):
    s = bare_session
    lab = c.create_status_label(s, "א", "in_progress")
    refuse("semantic_locked", c.update_status_label, s, lab, {"semantic": "blocked"})
    refuse("semantic_locked", c.update_status_label, s, lab, {"semantic": "in_progress"})
    refuse("semantic_locked", c.update_status_label, s, lab, {"name": "ב", "semantic": "blocked"})
    assert c.get_status_label(s.conn, lab)["name"] == "א"
    with pytest.raises(ValueError):
        c.update_status_label(s, lab, {"is_default": 0})
    for bad in ("", "IN_PROGRESS", "archived", None, 5, ["blocked"]):
        refuse("invalid_value", c.create_status_label, s, "x", bad)


def test_database_level_default_rules_hold_even_for_raw_sql(bare_session):
    conn = bare_session.conn
    raw_label(conn, "א", "waiting", default=1)
    with pytest.raises(sqlite3.IntegrityError):
        raw_label(conn, "ב", "waiting", default=1)
    raw_label(conn, "ג", "waiting", default=1, archived=True)  # an archived default does not count
    raw_label(conn, "ד", "blocked", default=1)
    with pytest.raises(sqlite3.IntegrityError):
        raw_label(conn, "ה", "bogus")


def test_services_repair_a_state_that_has_no_default_in_the_data(bare_session):
    s = bare_session
    conn = s.conn
    a = raw_label(conn, "ב-תווית", "waiting", sort_order=5)
    b = raw_label(conn, "א-תווית", "waiting", sort_order=5)
    assert c.default_status_label(conn, "waiting") is None
    c.archive_status_label(s, a)  # b is the only one left and has no default: it must be promoted
    assert c.default_status_label(conn, "waiting")["id"] == b
    # creating a label in a state that has labels but no default also repairs it
    conn.execute("UPDATE status_label SET is_default = 0 WHERE id = ?", (b,))
    new = c.create_status_label(s, "חדשה", "waiting")
    assert c.default_status_label(conn, "waiting")["id"] == new


def test_restoring_a_label_never_creates_a_second_default_and_fills_a_missing_one(bare_session):
    s = bare_session
    conn = s.conn
    a = c.create_status_label(s, "א", "on_hold")
    b = c.create_status_label(s, "ב", "on_hold")
    c.archive_status_label(s, a)  # b becomes the default
    c.restore_status_label(s, a)
    assert _defaults(conn)["on_hold"] == b
    conn.execute("UPDATE status_label SET archived_at = ?, is_default = 0 WHERE id = ?", (store.now(), b))
    c.restore_status_label(s, b)
    assert _defaults(conn)["on_hold"] in {a, b}
    # a default label archived through raw SQL keeps is_default=1 but is ignored; restore must not double up
    raw = raw_label(conn, "גלם", "cancelled", default=1, archived=True)
    live = c.create_status_label(s, "חי", "cancelled")
    assert _defaults(conn)["cancelled"] == live
    c.restore_status_label(s, raw)
    assert _defaults(conn)["cancelled"] == live
    assert c.get_status_label(conn, raw)["is_default"] == 0


def test_moving_labels_only_reorders_within_their_state(bare_session):
    s = bare_session
    conn = s.conn
    a1 = c.create_status_label(s, "א1", "in_progress")
    b1 = c.create_status_label(s, "ב1", "blocked")
    a2 = c.create_status_label(s, "א2", "in_progress")
    b2 = c.create_status_label(s, "ב2", "blocked")
    a3 = c.create_status_label(s, "א3", "in_progress")
    others_before = [r["id"] for r in c.list_status_labels(conn, semantic="blocked")]
    assert c.move_status_label(s, a3, c.UP) is True
    assert [r["id"] for r in c.list_status_labels(conn, semantic="in_progress")] == [a1, a3, a2]
    assert [r["id"] for r in c.list_status_labels(conn, semantic="blocked")] == others_before == [b1, b2]
    assert c.move_status_label(s, a1, c.UP) is False
    assert c.move_status_label(s, b2, c.DOWN) is False
    assert c.move_status_label(s, b1, c.DOWN) is True
    assert [r["id"] for r in c.list_status_labels(conn, semantic="blocked")] == [b2, b1]
    assert _defaults(conn)["in_progress"] == a1  # moving never changes defaults


def test_archived_labels_cannot_be_moved_or_made_default(bare_session):
    s = bare_session
    a = c.create_status_label(s, "א", "in_progress")
    b = c.create_status_label(s, "ב", "in_progress")
    c.archive_status_label(s, b)
    refuse("archived_item", c.move_status_label, s, b, c.UP)
    refuse("archived_ref", c.set_default_status_label, s, b)
    refuse("entity_not_found", c.set_default_status_label, s, 9999)
    refuse("invalid_value", c.reorder_status_labels, s, [a, b])
    c.reorder_status_labels(s, [a])


def test_random_status_label_operations_keep_one_default_per_state(bare_session):
    s = bare_session
    conn = s.conn
    rnd = random.Random(31337)
    ids: list[int] = []
    semantics: dict[int, str] = {}
    names = [f"תווית {i}" for i in range(10)]
    seen: set[str] = set()
    for _ in range(600):
        op = rnd.choice(["create", "create", "archive", "restore", "default", "move", "reorder", "rename"])
        try:
            if op == "create":
                state = rnd.choice(STATES)
                new = c.create_status_label(s, rnd.choice(names), state, is_default=rnd.random() < 0.3)
                ids.append(new)
                semantics[new] = state
            elif ids:
                pick = rnd.choice(ids)
                if op == "archive":
                    c.archive_status_label(s, pick)
                elif op == "restore":
                    c.restore_status_label(s, pick)
                elif op == "default":
                    c.set_default_status_label(s, pick)
                elif op == "move":
                    c.move_status_label(s, pick, rnd.choice([c.UP, c.DOWN]))
                elif op == "rename":
                    c.update_status_label(s, pick, {"name": rnd.choice(names)})
                elif op == "reorder":
                    active = [r["id"] for r in c.list_status_labels(conn)]
                    rnd.shuffle(active)
                    c.reorder_status_labels(s, active)
        except ValidationError as err:
            seen.add(err.code)
        _defaults(conn)
        assert not conn.execute(
            "SELECT 1 FROM status_label WHERE archived_at IS NOT NULL AND is_default = 1").fetchone()
        for row in conn.execute("SELECT id, semantic FROM status_label"):
            assert semantics[row["id"]] == row["semantic"]
    assert "state_needs_label" in seen


# ================================================================================================ independence and references


def test_records_that_use_archived_values_stay_readable_and_editable_without_breaking(bare_session):
    s = bare_session
    conn = s.conn
    cat = c.create_category(s, "רכש")
    new_cat = c.create_category(s, "מחקר")
    sub = c.create_subject(s, "כימיה")
    pri = c.create_priority(s, "דחוף")
    lab = c.create_status_label(s, "בעבודה", "in_progress")
    c.create_status_label(s, "בעבודה 2", "in_progress")
    tag = c.create_tag(s, "חשוב")
    task = new_task(s, "הזמנה", category_id=cat, subject_id=sub, priority_id=pri, status_label_id=lab)
    conn.execute("INSERT INTO task_tag (task_id, tag_id) VALUES (?, ?)", (task, tag))
    c.archive_category(s, cat)
    c.archive_subject(s, sub)
    c.archive_priority(s, pri)
    c.archive_status_label(s, lab)
    c.archive_tag(s, tag)
    row = conn.execute(
        "SELECT t.title, c.name AS cat, s.name AS sub, p.name AS pri, l.name AS lab, g.name AS tag"
        " FROM task t JOIN category c ON c.id = t.category_id JOIN subject s ON s.id = t.subject_id"
        " JOIN priority_level p ON p.id = t.priority_id JOIN status_label l ON l.id = t.status_label_id"
        " JOIN task_tag tt ON tt.task_id = t.id JOIN tag g ON g.id = tt.tag_id WHERE t.id = ?", (task,)).fetchone()
    assert tuple(row) == ("הזמנה", "רכש", "כימיה", "דחוף", "בעבודה", "חשוב")
    # editing the task while keeping the archived values is fine; switching to another archived value is not
    task_row = conn.execute("SELECT * FROM task WHERE id = ?", (task,)).fetchone()
    for table, column in (("category", "category_id"), ("subject", "subject_id"), ("priority_level", "priority_id"),
                          ("status_label", "status_label_id")):
        c.check_assignment(conn, table, task_row[column], task_row[column])
        refuse("archived_ref", c.check_assignment, conn, table, task_row[column], None)
        c.check_assignment(conn, table, None, task_row[column])  # clearing is always fine
    c.check_assignment(conn, "category", new_cat, task_row["category_id"])
    refuse("entity_not_found", c.check_assignment, conn, "category", 99999, task_row["category_id"])
    # renaming archived rows never touches the record
    c.update_category(s, cat, {"name": "רכש (ישן)"})
    assert conn.execute("SELECT category_id FROM task WHERE id = ?", (task,)).fetchone()[0] == cat
    assert c.usage_counts(conn, "category", cat) == {"projects": 0, "tasks": 1, "work_types": 0}
    assert c.usage_counts(conn, "tag", tag) == {"projects": 0, "tasks": 1}


def test_a_purchasing_task_in_an_rd_project_keeps_its_own_category(bare_session):
    s = bare_session
    conn = s.conn
    rd = c.create_category(s, "מו״פ")
    buy = c.create_category(s, "רכש")
    project = new_project(s, "פרויקט מו״פ", category_id=rd)
    task = new_task(s, "רכישת ציוד", project_id=project, category_id=buy)
    c.archive_category(s, rd)
    c.update_category(s, rd, {"name": "מחקר ופיתוח"})
    c.update_category(s, buy, {"name": "רכש וחשבות"})
    c.reorder_categories(s, [buy])
    c.restore_category(s, rd)
    assert conn.execute("SELECT category_id FROM task WHERE id = ?", (task,)).fetchone()[0] == buy
    assert conn.execute("SELECT category_id FROM project WHERE id = ?", (project,)).fetchone()[0] == rd
    assert c.usage_counts(conn, "category", buy) == {"projects": 0, "tasks": 1, "work_types": 0}
    assert c.usage_counts(conn, "category", rd) == {"projects": 1, "tasks": 0, "work_types": 0}


def test_classification_services_never_write_task_or_project_rows(bare_session):
    s = bare_session
    conn = s.conn
    cat = c.create_category(s, "א")
    sub = c.create_subject(s, "נ")
    pri = c.create_priority(s, "ע")
    lab = c.create_status_label(s, "ת", "in_progress")
    c.create_status_label(s, "ת2", "in_progress")
    tag = c.create_tag(s, "ג")
    project = new_project(s, "פ", category_id=cat, subject_id=sub, priority_id=pri, status_label_id=lab)
    task = new_task(s, "מ", project_id=project, category_id=cat, subject_id=sub, priority_id=pri, status_label_id=lab)
    conn.execute("INSERT INTO task_tag VALUES (?, ?)", (task, tag))
    def snapshot():
        return {
            t_: [tuple(r) for r in conn.execute("SELECT * FROM " + t_).fetchall()]
            for t_ in ("project", "task", "task_tag", "project_tag")
        }

    snap = snapshot()
    c.update_category(s, cat, {"name": "ב", "color": "#aabbcc"})
    c.archive_category(s, cat)
    c.restore_category(s, cat)
    c.archive_subject(s, sub)
    c.restore_subject(s, sub)
    c.create_priority(s, "חדש", rank=1)
    c.archive_priority(s, pri)
    c.restore_priority(s, pri)
    c.set_default_status_label(s, c.create_status_label(s, "ת3", "in_progress"))
    c.archive_status_label(s, lab)
    c.archive_tag(s, tag)
    c.restore_tag(s, tag)
    assert snapshot() == snap


def test_ensure_active_refuses_hostile_table_names_and_changes_nothing(bare_session):
    conn = bare_session.conn
    for table in ("person; DROP TABLE person", "audit_log", "meta", "sqlite_master", "", "nope", "person WHERE 1=1 --"):
        with pytest.raises(ValueError):
            c.ensure_active(conn, table, 1)
    for table in ("person", "audit_log", "task; DROP TABLE task"):
        with pytest.raises(ValueError):
            c.usage_counts(conn, table, 1)
    assert conn.execute("SELECT name FROM sqlite_master WHERE name = 'person'").fetchone()


def test_ensure_active_works_for_any_archivable_table(bare_session):
    s = bare_session
    conn = s.conn
    tables = {
        "category": c.create_category(s, "א"),
        "tag": c.create_tag(s, "ב"),
        "subject": c.create_subject(s, "ג"),
        "priority_level": c.create_priority(s, "ד"),
        "status_label": c.create_status_label(s, "ה", "in_progress"),
        "person": p.create_person(s, "ו"),
        "project": new_project(s),
        "task": new_task(s),
    }
    for table, row_id in tables.items():
        assert c.ensure_active(conn, table, row_id)["id"] == row_id
        conn.execute("UPDATE " + table + " SET archived_at = ? WHERE id = ?", (store.now(), row_id))
        refuse("archived_ref", c.ensure_active, conn, table, row_id)
        refuse("entity_not_found", c.ensure_active, conn, table, row_id + 1000)


# ================================================================================================ idempotence and audit


@pytest.mark.parametrize("kind", ["category", "tag", "subject", "priority", "status_label"])
def test_archive_and_restore_are_idempotent_and_audit_exactly_once(bare_session, kind):
    s = bare_session
    if kind == "status_label":
        c.create_status_label(s, "בסיס", "in_progress")
    table = {"priority": "priority_level"}.get(kind, kind)
    create = creators(s)[kind]
    row_id = create("נבדק")
    archive = getattr(c, f"archive_{kind}")
    restore = getattr(c, f"restore_{kind}")
    archive(s, row_id)
    archive(s, row_id)
    assert s.conn.execute("SELECT archived_at FROM " + table + " WHERE id = ?", (row_id,)).fetchone()[0]
    restore(s, row_id)
    restore(s, row_id)
    got = ops(s.conn, table, row_id)
    prefix = {"priority_level": "priority"}.get(table, table)
    assert got.count(f"{prefix}_archived") == 1 and got.count(f"{prefix}_restored") == 1, got


def test_every_mutation_is_attributed_to_the_actor_and_the_right_entity(bare_session):
    s = bare_session
    cat = c.create_category(s, "א")
    c.update_category(s, cat, {"name": "ב"})
    pid = p.create_person(s, "דנה")
    rows = [r for r in audit_rows(s.conn) if r["entity_kind"] in ("category", "person")]
    assert {r["actor_label"] for r in rows} == {"בודק"}
    assert [(r["entity_kind"], r["entity_id"], r["operation"]) for r in rows] == [
        ("category", cat, "category_created"), ("category", cat, "category_updated"), ("person", pid, "person_created"),
    ]
    changes = json.loads(rows[1]["changes_json"])
    assert changes["name"] == ["א", "ב"]


def test_every_operation_label_exists_and_is_hebrew_only():
    for op in (*c.AUDIT_OPERATIONS, *p.AUDIT_OPERATIONS):
        text = t(f"audit.op.{op}")
        assert any(ord(ch) in HEBREW for ch in text), op
        assert not any("a" <= ch.lower() <= "z" for ch in text), (op, text)
    assert len(set(c.AUDIT_OPERATIONS)) == len(c.AUDIT_OPERATIONS)
    assert not set(c.AUDIT_OPERATIONS) & set(p.AUDIT_OPERATIONS)


def test_no_service_error_falls_back_to_the_generic_message():
    """Every code the two modules raise renders a catalog message with its own parameters."""
    samples = [
        ValidationError("invalid_email", field="email"),
        ValidationError("invalid_notify", field="channels"),
        ValidationError("invalid_color", field="color"),
        ValidationError("subject_too_deep", limit=c.MAX_SUBJECT_DEPTH),
        ValidationError("state_needs_label", state="blocked", state_label=t("classification.state.blocked")),
        ValidationError("semantic_locked", field="semantic"),
        ValidationError("archived_item", entity="category", id=1),
        ValidationError("duplicate_name", entity="category", name="x"),
        ValidationError("required", field="name"),
        ValidationError("too_long", field="name", limit=120),
        ValidationError("invalid_value", field="name"),
        ValidationError("entity_not_found", entity="person", id=1),
        ValidationError("in_use", entity="person", id=1),
        ValidationError("cycle", entity="subject", id=1),
        ValidationError("archived_ref", entity="person", id=1),
    ]
    generic = t("error.unexpected")
    for err in samples:
        message = err.user_message()
        assert message != generic, err.code
        assert not any("a" <= ch.lower() <= "z" for ch in message), (err.code, message)
