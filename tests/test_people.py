"""People service: CRUD, duplicates, search, notification preferences, references, deletion, audit, read-only."""

from __future__ import annotations

import inspect
import json
import re
import sqlite3
from pathlib import Path

import pytest

from researchmanager.core import people, store
from researchmanager.errors import ReadOnlyWorkspace, ValidationError
from researchmanager.i18n import has_key, t

NOW = "2026-01-01T00:00:00Z"


# ------------------------------------------------------------------------------------------------ helpers


def audit(conn, entity_id=None, kind="person"):
    sql = "SELECT * FROM audit_log WHERE entity_kind = ?"
    args: list = [kind]
    if entity_id is not None:
        sql += " AND entity_id = ?"
        args.append(entity_id)
    return conn.execute(sql + " ORDER BY id", args).fetchall()


def ops(conn, entity_id=None):
    return [r["operation"] for r in audit(conn, entity_id)]


def count(conn, table):
    return conn.execute("SELECT COUNT(*) FROM " + table).fetchone()[0]  # noqa: S608 - test helper, fixed names


def refuse(code, fn, *args, **kwargs):
    with pytest.raises(ValidationError) as info:
        fn(*args, **kwargs)
    assert info.value.code == code, (info.value.code, args, kwargs)
    return info.value


def new_project(session, name="פרויקט א", **extra):
    return store.insert(session, "project", {"name": name, "name_norm": store.norm(name), **extra}, kind="project")


def new_task(session, title="משימה א", **extra):
    return store.insert(session, "task", {"title": title, "title_norm": store.norm(title), **extra}, kind="task")


def member(conn, table, entity_id, person_id, role):
    column = "project_id" if table == "project_member" else "task_id"
    conn.execute(
        "INSERT INTO " + table + " (" + column + ", person_id, role, created_at) VALUES (?, ?, ?, ?)",  # noqa: S608
        (entity_id, person_id, role, NOW),
    )


def field_value_reference(session, task_id, person_id):
    conn = session.conn
    wt = store.insert(session, "work_type", {"name": "סוג", "name_norm": store.norm("סוג")}, kind="work_type")
    fd = store.insert(
        session, "field_definition",
        {"work_type_id": wt, "key": "owner_f", "label": "בעלים", "data_type": "person"}, kind="field_definition",
    )
    conn.execute("INSERT INTO task_field_value (task_id, field_id, v_person_id) VALUES (?, ?, ?)", (task_id, fd, person_id))


def stage_reference(conn, task_id, person_id, *, deliverable=False):
    """A published workflow version, an instance on the task, a stage owned by the person (and a deliverable)."""
    q = conn.execute
    did = q(
        "INSERT INTO workflow_definition (uid, name, name_norm, created_at, updated_at) VALUES ('wd', 'w', 'w', ?, ?)",
        (NOW, NOW),
    ).lastrowid
    vid = q(
        "INSERT INTO workflow_version (uid, definition_id, version_no, status, created_at)"
        " VALUES ('wv', ?, 1, 'draft', ?)", (did, NOW),
    ).lastrowid
    sid = q(
        "INSERT INTO stage_def (uid, version_id, stage_key, name, is_initial) VALUES ('sd', ?, 'ab', 'א', 1)", (vid,)
    ).lastrowid
    ddef = q("INSERT INTO deliverable_def (uid, version_id, stage_id, name) VALUES ('dd', ?, ?, 'תוצר')", (vid, sid)).lastrowid
    q("UPDATE workflow_version SET status = 'published', published_at = ? WHERE id = ?", (NOW, vid))
    inst = q(
        "INSERT INTO workflow_instance (uid, task_id, version_id, started_at, created_at, updated_at)"
        " VALUES ('wi', ?, ?, ?, ?, ?)", (task_id, vid, NOW, NOW, NOW),
    ).lastrowid
    owner = None if deliverable else person_id
    si = q(
        "INSERT INTO stage_instance (uid, instance_id, stage_def_id, stage_key, owner_person_id, created_at, updated_at)"
        " VALUES ('si', ?, ?, 'ab', ?, ?, ?)", (inst, sid, owner, NOW, NOW),
    ).lastrowid
    if deliverable:
        q(
            "INSERT INTO deliverable_instance (uid, stage_instance_id, deliverable_def_id, owner_person_id,"
            " created_at, updated_at) VALUES ('di', ?, ?, ?, ?, ?)", (si, ddef, person_id, NOW, NOW),
        )


# ------------------------------------------------------------------------------------------------ create


def test_create_minimal_person(bare_session):
    pid = people.create_person(bare_session, "דנה לוי")
    row = people.get_person(bare_session.conn, pid)
    assert row["display_name"] == "דנה לוי"
    assert row["name_norm"] == store.norm("דנה לוי")
    assert row["email"] is row["phone"] is row["department"] is row["role_title"] is row["notes"] is None
    assert row["archived_at"] is None
    assert row["uid"] and row["created_at"] and row["updated_at"]
    assert row["notify_json"] == "{}"
    assert json.loads(row["notify_json"]) == {}
    assert people.notification_prefs(row) == people.default_notification_prefs()


def test_create_full_person_stores_trimmed_values(bare_session):
    pid = people.create_person(
        bare_session, "  רון   אבן ", email=" ron@example.org ", phone=" 03-1234567 ",
        department="  מעבדה  כימית", role_title=" חוקר ", notes="  הערה\nבשתי שורות  ",
    )
    row = people.get_person(bare_session.conn, pid)
    assert row["display_name"] == "רון אבן"
    assert row["email"] == "ron@example.org"
    assert row["phone"] == "03-1234567"
    assert row["department"] == "מעבדה כימית"
    assert row["role_title"] == "חוקר"
    assert row["notes"] == "הערה\nבשתי שורות"


def test_create_is_audited_with_actor(bare_session):
    pid = people.create_person(bare_session, "דנה לוי", email="dana@example.org")
    (row,) = audit(bare_session.conn, pid)
    assert (row["operation"], row["entity_kind"], row["actor_label"]) == ("person_created", "person", "בודק")
    changes = json.loads(row["changes_json"])
    # the name is recorded, the e-mail only as "a value was set" (specification section 27: minimise personal data)
    assert changes["display_name"] == [None, "דנה לוי"] and changes["email"] == [None, people.AUDIT_WITHHELD]
    assert "name_norm" not in changes and "dana@example.org" not in row["changes_json"]


def test_ids_are_unique_and_uids_stable(bare_session):
    a = people.create_person(bare_session, "אדם א")
    b = people.create_person(bare_session, "אדם ב")
    assert a != b
    uid = people.get_person(bare_session.conn, a)["uid"]
    people.update_person(bare_session, a, {"display_name": "אדם א׳"})
    assert people.get_person(bare_session.conn, a)["uid"] == uid


def test_bad_names_are_refused(bare_session):
    cases = [
        ("", "required"),
        ("   ", "required"),
        (None, "required"),
        ("\u05b0\u05b1\u05b2", "required"),  # only niqqud marks: nothing left once normalised
        ("דנה\x00לוי", "invalid_value"),
        ("דנה\x07", "invalid_value"),
        ("א" * 121, "too_long"),
    ]
    for name, code in cases:
        refuse(code, people.create_person, bare_session, name)
    assert count(bare_session.conn, "person") == 0
    assert audit(bare_session.conn) == []


def test_name_length_boundary(bare_session):
    pid = people.create_person(bare_session, "א" * 120)
    assert len(people.get_person(bare_session.conn, pid)["display_name"]) == 120


def test_name_whitespace_runs_and_newlines_collapse(bare_session):
    pid = people.create_person(bare_session, "דנה \t\n  לוי")
    assert people.get_person(bare_session.conn, pid)["display_name"] == "דנה לוי"


def test_valid_emails_are_accepted(bare_session):
    valid = [
        "a@b.co",
        "dana.levi+lab@example.org",
        "דנה@דוגמה.ישראל",
        "x@sub.domain.example.com",
        "A.B@Example.ORG",
        "a" * 64 + "@example.org",
    ]
    for i, email in enumerate(valid):
        pid = people.create_person(bare_session, f"אדם {i}", email=email)
        assert people.get_person(bare_session.conn, pid)["email"] == email


def test_invalid_emails_are_refused(bare_session):
    invalid = [
        "plainaddress",
        "@example.org",
        "dana@",
        "dana@example",
        "dana@@example.org",
        "dana@exa mple.org",
        "da na@example.org",
        "dana@example..org",
        "dana@.example.org",
        "dana@example.org.",
        "dana@example.\x00org",
        "a" * 65 + "@example.org",
        "mailto:dana@example.org x",
    ]
    for email in invalid:
        refuse("invalid_email", people.create_person, bare_session, "אדם", email=email)
    assert count(bare_session.conn, "person") == 0


def test_email_length_limit(bare_session):
    too_long = "a" * 60 + "@" + "b" * 190 + ".org"
    assert len(too_long) > people.EMAIL_MAX
    refuse("too_long", people.create_person, bare_session, "אדם", email=too_long)


def test_empty_email_means_none(bare_session):
    pid = people.create_person(bare_session, "אדם", email="   ")
    assert people.get_person(bare_session.conn, pid)["email"] is None


def test_optional_text_length_boundaries_and_control_characters(bare_session):
    for i, (field, limit) in enumerate(
        [("phone", people.PHONE_MAX), ("department", people.FIELD_MAX), ("role_title", people.FIELD_MAX)]
    ):
        pid = people.create_person(bare_session, f"אדם {i}", **{field: "1" * limit})
        assert len(people.get_person(bare_session.conn, pid)[field]) == limit
        refuse("too_long", people.create_person, bare_session, "אדם אחר", **{field: "1" * (limit + 1)})
        refuse("invalid_value", people.create_person, bare_session, "אדם אחר", **{field: "ab\x00c"})


def test_notes_limit(bare_session):
    pid = people.create_person(bare_session, "אדם", notes="x" * people.NOTES_MAX)
    assert len(people.get_person(bare_session.conn, pid)["notes"]) == people.NOTES_MAX
    refuse("too_long", people.create_person, bare_session, "אדם אחר", notes="x" * (people.NOTES_MAX + 1))


# ------------------------------------------------------------------------------------------------ duplicates


def test_same_name_and_email_is_a_duplicate_across_case_niqqud_and_final_letters(bare_session):
    people.create_person(bare_session, "אברהם לוי", email="av@example.org")
    for name, email in [
        ("אברהם לוי", "av@example.org"),
        ("אַבְרָהָם לֵוִי", "AV@EXAMPLE.ORG"),  # niqqud + e-mail case
        ("אברהמ לוי", "av@example.org"),  # final mem written as a medial letter
        ("  אברהם   לוי ", " av@example.org "),
    ]:
        refuse("duplicate_name", people.create_person, bare_session, name, email=email)
    assert count(bare_session.conn, "person") == 1


def test_same_name_without_any_email_is_a_duplicate(bare_session):
    people.create_person(bare_session, "דנה לוי")
    refuse("duplicate_name", people.create_person, bare_session, "דָּנָה לֵוִי")


def test_homonyms_with_different_email_are_allowed(bare_session):
    a = people.create_person(bare_session, "דנה לוי", email="a@example.org")
    b = people.create_person(bare_session, "דנה לוי", email="b@example.org")
    c = people.create_person(bare_session, "דנה לוי")  # no e-mail differs from having one
    assert len({a, b, c}) == 3


def test_archived_person_does_not_block_the_name_but_blocks_restore(bare_session):
    first = people.create_person(bare_session, "דנה לוי", email="d@example.org")
    people.archive_person(bare_session, first)
    second = people.create_person(bare_session, "דנה לוי", email="d@example.org")
    refuse("duplicate_name", people.restore_person, bare_session, first)
    assert people.get_person(bare_session.conn, first)["archived_at"] is not None
    people.archive_person(bare_session, second)
    people.restore_person(bare_session, first)
    assert people.get_person(bare_session.conn, first)["archived_at"] is None


def test_update_into_a_duplicate_is_refused_and_leaves_the_row_alone(bare_session):
    people.create_person(bare_session, "דנה לוי", email="a@example.org")
    other = people.create_person(bare_session, "דנה לוי", email="b@example.org")
    refuse("duplicate_name", people.update_person, bare_session, other, {"email": "A@example.org"})
    assert people.get_person(bare_session.conn, other)["email"] == "b@example.org"
    # another person's name collides only together with the e-mail
    third = people.create_person(bare_session, "רון", email="a@example.org")
    refuse("duplicate_name", people.update_person, bare_session, third, {"display_name": "דנה לֵוִי"})


def test_update_to_own_current_values_is_not_a_duplicate(bare_session):
    pid = people.create_person(bare_session, "דנה לוי", email="a@example.org")
    assert people.update_person(bare_session, pid, {"display_name": "דנה לוי", "email": "a@example.org"}) is False
    assert people.update_person(bare_session, pid, {"display_name": "דנה לוי "}) is False


# ------------------------------------------------------------------------------------------------ update


def test_update_changes_fields_and_normalised_name(bare_session):
    pid = people.create_person(bare_session, "דנה לוי", email="a@example.org", phone="1", department="ד")
    assert people.update_person(bare_session, pid, {"display_name": "דנה כהן", "role_title": "חוקרת"}) is True
    row = people.get_person(bare_session.conn, pid)
    assert (row["display_name"], row["name_norm"], row["role_title"]) == ("דנה כהן", store.norm("דנה כהן"), "חוקרת")
    assert row["email"] == "a@example.org"  # untouched
    last = audit(bare_session.conn, pid)[-1]
    assert last["operation"] == "person_updated"
    changes = json.loads(last["changes_json"])
    assert changes["display_name"] == ["דנה לוי", "דנה כהן"] and changes["role_title"] == [None, "חוקרת"]
    assert "name_norm" not in changes and "updated_at" not in changes


def test_update_can_clear_optional_fields(bare_session):
    pid = people.create_person(bare_session, "אדם", email="a@example.org", phone="1", department="ד", role_title="ת", notes="ה")
    people.update_person(bare_session, pid, {"email": None, "phone": "", "department": "  ", "role_title": None, "notes": ""})
    row = people.get_person(bare_session.conn, pid)
    assert row["email"] is row["phone"] is row["department"] is row["role_title"] is row["notes"] is None


def test_noop_update_writes_nothing(bare_session):
    pid = people.create_person(bare_session, "אדם", phone="1")
    before = len(audit(bare_session.conn, pid))
    assert people.update_person(bare_session, pid, {"phone": "1"}) is False
    assert people.update_person(bare_session, pid, {}) is False
    assert len(audit(bare_session.conn, pid)) == before


def test_update_validation_leaves_row_unchanged(bare_session):
    pid = people.create_person(bare_session, "אדם", email="a@example.org")
    before = dict(people.get_person(bare_session.conn, pid))
    cases = [
        ({"display_name": ""}, "required"),
        ({"display_name": "א" * 121}, "too_long"),
        ({"email": "nope"}, "invalid_email"),
        ({"phone": "9" * 41}, "too_long"),
        ({"notes": "x" * 5001}, "too_long"),
    ]
    for changes, code in cases:
        refuse(code, people.update_person, bare_session, pid, changes)
    assert dict(people.get_person(bare_session.conn, pid)) == before


def test_update_rejects_unknown_and_protected_fields(bare_session):
    pid = people.create_person(bare_session, "אדם")
    for key in ("archived_at", "uid", "notify_json", "id", "created_at", "name_norm"):
        with pytest.raises(ValueError):  # noqa: PT011 - programming error, not a user error
            people.update_person(bare_session, pid, {key: "x"})


def test_update_missing_person(bare_session):
    refuse("entity_not_found", people.update_person, bare_session, 9999, {"notes": "x"})


def test_archived_person_can_still_be_edited(bare_session):
    pid = people.create_person(bare_session, "אדם")
    people.archive_person(bare_session, pid)
    assert people.update_person(bare_session, pid, {"notes": "עזב את המחלקה"}) is True
    row = people.get_person(bare_session.conn, pid)
    assert row["notes"] == "עזב את המחלקה" and row["archived_at"] is not None


# ------------------------------------------------------------------------------------------------ archive / restore


def test_archive_and_restore_cycle(bare_session):
    pid = people.create_person(bare_session, "דנה לוי", email="d@example.org", notes="חשוב")
    people.archive_person(bare_session, pid)
    row = people.get_person(bare_session.conn, pid)
    assert row["archived_at"] is not None
    people.restore_person(bare_session, pid)
    row = people.get_person(bare_session.conn, pid)
    assert row["archived_at"] is None
    assert (row["display_name"], row["email"], row["notes"]) == ("דנה לוי", "d@example.org", "חשוב")
    assert ops(bare_session.conn, pid) == ["person_created", "person_archived", "person_restored"]


def test_archive_and_restore_are_idempotent(bare_session):
    pid = people.create_person(bare_session, "אדם")
    people.restore_person(bare_session, pid)  # already active: nothing
    people.archive_person(bare_session, pid)
    people.archive_person(bare_session, pid)
    assert ops(bare_session.conn, pid) == ["person_created", "person_archived"]


def test_archive_restore_missing_person(bare_session):
    refuse("entity_not_found", people.archive_person, bare_session, 77)
    refuse("entity_not_found", people.restore_person, bare_session, 77)


def test_archiving_never_breaks_references(bare_session):
    conn = bare_session.conn
    pid = people.create_person(bare_session, "דנה")
    proj = new_project(bare_session)
    task = new_task(bare_session, project_id=proj)
    member(conn, "project_member", proj, pid, "leader")
    member(conn, "task_member", task, pid, "owner")
    before = people.person_references(conn, pid)
    people.archive_person(bare_session, pid)
    assert people.person_references(conn, pid) == before
    assert conn.execute("SELECT COUNT(*) FROM project_member WHERE person_id = ?", (pid,)).fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM task_member WHERE person_id = ?", (pid,)).fetchone()[0] == 1
    people.restore_person(bare_session, pid)
    assert people.person_references(conn, pid) == before


def test_ensure_active_person_refuses_inactive_people_for_new_assignments(bare_session):
    pid = people.create_person(bare_session, "אדם")
    assert people.ensure_active_person(bare_session.conn, pid)["id"] == pid
    people.archive_person(bare_session, pid)
    refuse("archived_ref", people.ensure_active_person, bare_session.conn, pid)
    refuse("entity_not_found", people.ensure_active_person, bare_session.conn, 4242)
    people.restore_person(bare_session, pid)
    assert people.ensure_active_person(bare_session.conn, pid)["id"] == pid


# ------------------------------------------------------------------------------------------------ list / search


def make_roster(session):
    ids = {
        "dana": people.create_person(session, "דנה לוי", email="Dana.Levi@Example.org", department="כימיה", role_title="חוקרת"),
        "avraham": people.create_person(session, "אברהם כהן", department="פיזיקה", role_title="מנהל מעבדה"),
        "ron": people.create_person(session, "רון אבן", email="ron@lab.example.org", department="כימיה"),
        "gone": people.create_person(session, "גל ישן", department="כימיה"),
    }
    people.archive_person(session, ids["gone"])
    return ids


def names(rows):
    return [r["display_name"] for r in rows]


def test_list_orders_by_name_and_hides_inactive_by_default(bare_session):
    ids = make_roster(bare_session)
    active = people.list_people(bare_session.conn)
    assert names(active) == ["אברהם כהן", "דנה לוי", "רון אבן"]
    everyone = people.list_people(bare_session.conn, include_archived=True)
    assert names(everyone) == ["אברהם כהן", "דנה לוי", "רון אבן", "גל ישן"]  # inactive last
    assert everyone[-1]["id"] == ids["gone"]


def test_list_order_is_deterministic_for_equal_names(bare_session):
    a = people.create_person(bare_session, "דנה", email="1@example.org")
    b = people.create_person(bare_session, "דנה", email="2@example.org")
    c = people.create_person(bare_session, "דנה", email="3@example.org")
    assert [r["id"] for r in people.list_people(bare_session.conn)] == [a, b, c]


def test_list_on_empty_workspace(bare_session):
    assert people.list_people(bare_session.conn) == []
    assert people.list_people(bare_session.conn, query="דנה") == []


SEARCH_CASES = [
    ("דנה", ["דנה לוי"]),
    ("דָּנָה", ["דנה לוי"]),  # niqqud in the query
    ("לֵוִי", ["דנה לוי"]),
    ("אברהמ", ["אברהם כהן"]),  # final letter typed as a medial one
    ("אברהם", ["אברהם כהן"]),
    ("DANA.LEVI@example", ["דנה לוי"]),  # e-mail, any case
    ("lab.example", ["רון אבן"]),
    ("כימיה", ["דנה לוי", "רון אבן"]),  # department
    ("פיזיקה", ["אברהם כהן"]),
    ("מנהל", ["אברהם כהן"]),  # role title
    ("כימיה חוקרת", ["דנה לוי"]),  # every word must match, in any field
    ("דנה פיזיקה", []),
    ("  דנה   ", ["דנה לוי"]),
    ("", ["אברהם כהן", "דנה לוי", "רון אבן"]),
    ("   ", ["אברהם כהן", "דנה לוי", "רון אבן"]),
    ("לא קיים", []),
    ("ישן", []),  # inactive people are not listed by default
]


def test_search(bare_session):
    make_roster(bare_session)
    for query, expected in SEARCH_CASES:
        assert names(people.list_people(bare_session.conn, query=query)) == expected, query


def test_search_can_include_inactive_people(bare_session):
    make_roster(bare_session)
    assert names(people.list_people(bare_session.conn, include_archived=True, query="ישן")) == ["גל ישן"]


def test_search_matches_niqqud_stored_in_the_name(bare_session):
    people.create_person(bare_session, "שָׁלוֹם בֵּן-דָּוִד")
    assert names(people.list_people(bare_session.conn, query="שלום")) == ["שָׁלוֹם בֵּן-דָּוִד"]
    assert names(people.list_people(bare_session.conn, query="בן-דוד")) == ["שָׁלוֹם בֵּן-דָּוִד"]


def test_search_treats_sql_wildcards_literally(bare_session):
    people.create_person(bare_session, "אלף")
    people.create_person(bare_session, "בית 50% מחויב")
    people.create_person(bare_session, "גימל_דלת")
    assert names(people.list_people(bare_session.conn, query="%")) == ["בית 50% מחויב"]
    assert names(people.list_people(bare_session.conn, query="_")) == ["גימל_דלת"]


def test_get_person_missing_is_none(bare_session):
    assert people.get_person(bare_session.conn, 12345) is None


# ------------------------------------------------------------------------------------------------ notifications


def test_defaults_cover_every_channel_and_event():
    prefs = people.default_notification_prefs()
    assert set(prefs["channels"]) == set(people.NOTIFY_CHANNELS)
    assert set(prefs["events"]) == set(people.NOTIFY_EVENTS)
    assert prefs["channels"] == {"in_app": True, "windows": False, "email": False}
    assert all(isinstance(v, bool) for section in prefs.values() for v in section.values())


def test_default_prefs_are_a_copy():
    prefs = people.default_notification_prefs()
    prefs["channels"]["email"] = True
    assert people.default_notification_prefs()["channels"]["email"] is False
    assert people.DEFAULT_NOTIFY["channels"]["email"] is False


def test_set_partial_prefs_merges_and_stores_the_full_normalised_set(bare_session):
    pid = people.create_person(bare_session, "אדם")
    result = people.set_notification_prefs(bare_session, pid, {"channels": {"email": True}, "events": {"weekly_summary": True}})
    assert result["channels"]["email"] is True and result["events"]["weekly_summary"] is True
    assert result["channels"]["in_app"] is True  # untouched default
    stored = json.loads(people.get_person(bare_session.conn, pid)["notify_json"])
    assert stored == result
    # a second partial change keeps the first one
    result2 = people.set_notification_prefs(bare_session, pid, {"events": {"assignment": False}})
    assert result2["channels"]["email"] is True and result2["events"]["assignment"] is False
    assert people.notification_prefs(people.get_person(bare_session.conn, pid)) == result2


def test_set_prefs_is_audited_and_idempotent(bare_session):
    pid = people.create_person(bare_session, "אדם")
    people.set_notification_prefs(bare_session, pid, {"channels": {"windows": True}})
    people.set_notification_prefs(bare_session, pid, {"channels": {"windows": True}})  # same: no new row
    assert ops(bare_session.conn, pid) == ["person_created", "person_notifications_updated"]


def test_invalid_prefs_are_refused_and_change_nothing(bare_session):
    pid = people.create_person(bare_session, "אדם")
    bad_values = [
        {"channels": {"sms": True}},
        {"events": {"nope": True}},
        {"events": {"assignment": "yes"}},
        {"events": {"assignment": 1}},
        {"channels": {"email": None}},
        {"channels": ["in_app"]},
        {"channels": "in_app"},
        {"other": {}},
        {"channels": {"email": True}, "extra": {}},
        "not a mapping",
        None,
        [],
    ]
    for bad in bad_values:
        refuse("invalid_notify", people.set_notification_prefs, bare_session, pid, bad)
    row = people.get_person(bare_session.conn, pid)
    assert row["notify_json"] == "{}"
    assert ops(bare_session.conn, pid) == ["person_created"]


def test_create_with_notify_prefs(bare_session):
    pid = people.create_person(bare_session, "אדם", notify={"channels": {"email": True}})
    assert people.notification_prefs(people.get_person(bare_session.conn, pid))["channels"]["email"] is True
    refuse("invalid_notify", people.create_person, bare_session, "אדם אחר", notify={"events": {"zzz": True}})
    assert count(bare_session.conn, "person") == 1


def test_set_prefs_missing_person(bare_session):
    refuse("entity_not_found", people.set_notification_prefs, bare_session, 31337, {})


def _plant_notify_json(conn, pid, stored):
    """The schema now requires a JSON object; a file written by another tool may hold anything, so the readers are
    tested against rows planted with CHECK constraints off."""
    conn.execute("PRAGMA ignore_check_constraints=ON")
    try:
        conn.execute("UPDATE person SET notify_json = ? WHERE id = ?", (stored, pid))
    finally:
        conn.execute("PRAGMA ignore_check_constraints=OFF")


def test_reading_tolerates_odd_stored_json(bare_session):
    pid = people.create_person(bare_session, "אדם")
    cases = [
        ("{}", False, False),
        ("[1, 2]", False, False),  # valid JSON of the wrong shape
        ("null", False, False),
        ('{"channels": {"windows": true, "email": "yes", "bogus": true}, "events": 5}', True, False),
        ('{"channels": [true]}', False, False),
    ]
    for stored, expected_windows, expected_email in cases:
        _plant_notify_json(bare_session.conn, pid, stored)
        prefs = people.notification_prefs(people.get_person(bare_session.conn, pid))
        assert prefs["channels"]["windows"] is expected_windows, stored
        assert prefs["channels"]["email"] is expected_email, stored
        assert set(prefs["events"]) == set(people.NOTIFY_EVENTS)
        assert "bogus" not in prefs["channels"]


def test_notification_prefs_accepts_text_and_none():
    assert people.notification_prefs(None) == people.default_notification_prefs()
    assert people.notification_prefs("") == people.default_notification_prefs()
    assert people.notification_prefs("{not json") == people.default_notification_prefs()
    assert people.notification_prefs('{"channels": {"email": true}}')["channels"]["email"] is True


def test_every_notification_kind_role_and_state_has_a_hebrew_label():
    from researchmanager.core.constants import PROJECT_ROLES, TASK_ROLES

    for key in people.NOTIFY_CHANNELS:
        assert has_key(f"people.channel.{key}"), key
    for key in people.NOTIFY_EVENTS:
        assert has_key(f"people.event.{key}"), key
    for key in {*PROJECT_ROLES, *TASK_ROLES}:
        assert has_key(f"people.role.{key}"), key


# ------------------------------------------------------------------------------------------------ references


def test_references_for_a_person_without_work(bare_session):
    pid = people.create_person(bare_session, "אדם")
    refs = people.person_references(bare_session.conn, pid)
    assert refs.project_roles == {"leader": 0, "participant": 0, "reviewer": 0, "observer": 0}
    assert refs.task_roles == {"owner": 0, "collaborator": 0, "reviewer": 0, "observer": 0}
    assert refs.total_references == 0
    assert (refs.projects_total, refs.projects_led, refs.projects_involved) == (0, 0, 0)
    assert (refs.tasks_total, refs.tasks_owned, refs.tasks_involved) == (0, 0, 0)


def test_references_split_by_role_and_count_distinct_work(bare_session):
    conn = bare_session.conn
    pid = people.create_person(bare_session, "דנה")
    other = people.create_person(bare_session, "רון")
    a = new_project(bare_session, "א")
    b = new_project(bare_session, "ב")
    c = new_project(bare_session, "ג")
    member(conn, "project_member", a, pid, "leader")
    member(conn, "project_member", a, pid, "reviewer")  # two roles in one project: counted once overall
    member(conn, "project_member", b, pid, "participant")
    member(conn, "project_member", c, pid, "observer")
    member(conn, "project_member", c, other, "leader")  # somebody else
    t1, t2, t3 = (new_task(bare_session, f"משימה {i}", project_id=a) for i in range(3))
    member(conn, "task_member", t1, pid, "owner")
    member(conn, "task_member", t1, pid, "reviewer")
    member(conn, "task_member", t2, pid, "collaborator")
    member(conn, "task_member", t3, other, "owner")
    refs = people.person_references(conn, pid)
    assert refs.project_roles == {"leader": 1, "participant": 1, "reviewer": 1, "observer": 1}
    assert refs.task_roles == {"owner": 1, "collaborator": 1, "reviewer": 1, "observer": 0}
    assert (refs.projects_total, refs.projects_led, refs.projects_involved) == (3, 1, 2)
    assert (refs.tasks_total, refs.tasks_owned, refs.tasks_involved) == (2, 1, 1)
    assert refs.projects_led + refs.projects_involved == refs.projects_total
    assert refs.tasks_owned + refs.tasks_involved == refs.tasks_total
    assert refs.total_references == 5
    assert people.person_references(conn, other).projects_led == 1


def test_references_can_leave_archived_work_out(bare_session):
    conn = bare_session.conn
    pid = people.create_person(bare_session, "דנה")
    live = new_project(bare_session, "חי")
    old = new_project(bare_session, "ישן")
    member(conn, "project_member", live, pid, "leader")
    member(conn, "project_member", old, pid, "participant")
    live_task = new_task(bare_session, "חי", project_id=live)
    old_task = new_task(bare_session, "ישן", project_id=live)
    member(conn, "task_member", live_task, pid, "owner")
    member(conn, "task_member", old_task, pid, "collaborator")
    store.update(bare_session, "project", old, {"archived_at": store.now()}, kind="project")
    store.update(bare_session, "task", old_task, {"archived_at": store.now()}, kind="task")
    everything = people.person_references(conn, pid)
    current = people.person_references(conn, pid, include_archived=False)
    assert (everything.projects_total, everything.tasks_total) == (2, 2)
    assert (current.projects_total, current.tasks_total) == (1, 1)
    assert current.project_roles["participant"] == 0 and current.task_roles["collaborator"] == 0
    assert current.project_roles["leader"] == 1 and current.task_roles["owner"] == 1


def test_references_count_steps_stages_deliverables_and_field_values(bare_session):
    conn = bare_session.conn
    pid = people.create_person(bare_session, "דנה")
    task = new_task(bare_session)
    store.insert(bare_session, "step", {"task_id": task, "name": "צעד", "assignee_id": pid}, kind="step")
    field_value_reference(bare_session, task, pid)
    stage_reference(conn, task, pid, deliverable=True)
    refs = people.person_references(conn, pid)
    assert (refs.steps_assigned, refs.field_values, refs.deliverables_owned, refs.stages_owned) == (1, 1, 1, 0)
    assert refs.projects_total == refs.tasks_total == 0
    assert refs.total_references == 3


def test_references_unknown_person(bare_session):
    refuse("entity_not_found", people.person_references, bare_session.conn, 555)


# ------------------------------------------------------------------------------------------------ delete


def test_delete_unreferenced_person(bare_session):
    pid = people.create_person(bare_session, "דנה לוי", email="d@example.org")
    people.delete_person(bare_session, pid)
    assert people.get_person(bare_session.conn, pid) is None
    last = audit(bare_session.conn, pid)[-1]
    assert last["operation"] == "person_deleted"
    assert last["changes_json"] is None  # the delete row says nothing about the person
    assert ops(bare_session.conn, pid) == ["person_created", "person_deleted"]


def test_delete_archived_unreferenced_person(bare_session):
    pid = people.create_person(bare_session, "דנה")
    people.archive_person(bare_session, pid)
    people.delete_person(bare_session, pid)
    assert people.get_person(bare_session.conn, pid) is None


def test_delete_missing_person(bare_session):
    refuse("entity_not_found", people.delete_person, bare_session, 808)


@pytest.mark.parametrize("kind", ["project_member", "task_member", "step", "field_value", "stage", "deliverable"])
def test_delete_is_refused_while_anything_refers_to_the_person(bare_session, kind):
    conn = bare_session.conn
    pid = people.create_person(bare_session, "דנה")
    project = new_project(bare_session)
    task = new_task(bare_session, project_id=project)
    if kind == "project_member":
        member(conn, "project_member", project, pid, "observer")
    elif kind == "task_member":
        member(conn, "task_member", task, pid, "reviewer")
    elif kind == "step":
        store.insert(bare_session, "step", {"task_id": task, "name": "צעד", "assignee_id": pid}, kind="step")
    elif kind == "field_value":
        field_value_reference(bare_session, task, pid)
    else:
        stage_reference(conn, task, pid, deliverable=(kind == "deliverable"))
    error = refuse("in_use", people.delete_person, bare_session, pid)
    assert error.params["entity"] == "person" and "ארכיון" in error.user_message()
    assert people.get_person(conn, pid) is not None
    assert "person_deleted" not in ops(conn, pid)


def test_delete_is_refused_even_when_the_person_is_inactive_and_work_archived(bare_session):
    conn = bare_session.conn
    pid = people.create_person(bare_session, "דנה")
    project = new_project(bare_session)
    member(conn, "project_member", project, pid, "leader")
    people.archive_person(bare_session, pid)
    store.update(bare_session, "project", project, {"archived_at": store.now()}, kind="project")
    refuse("in_use", people.delete_person, bare_session, pid)


def test_delete_after_references_are_gone(bare_session):
    conn = bare_session.conn
    pid = people.create_person(bare_session, "דנה")
    project = new_project(bare_session)
    member(conn, "project_member", project, pid, "leader")
    refuse("in_use", people.delete_person, bare_session, pid)
    conn.execute("DELETE FROM project_member WHERE person_id = ?", (pid,))
    people.delete_person(bare_session, pid)
    assert people.get_person(conn, pid) is None


# ------------------------------------------------------------------------------------------------ atomicity


class Boom(RuntimeError):
    pass


def test_failure_while_creating_leaves_no_partial_state(bare_session, monkeypatch):
    def failing(*_args, **_kwargs):
        raise Boom

    monkeypatch.setattr(bare_session, "record", failing)
    with pytest.raises(Boom):
        people.create_person(bare_session, "דנה")
    assert count(bare_session.conn, "person") == 0
    assert audit(bare_session.conn) == []
    assert not bare_session.conn.in_transaction


def test_failure_while_deleting_keeps_the_person(bare_session, monkeypatch):
    pid = people.create_person(bare_session, "דנה")

    def failing(*_args, **_kwargs):
        raise Boom

    monkeypatch.setattr(bare_session, "record", failing)
    with pytest.raises(Boom):
        people.delete_person(bare_session, pid)
    assert people.get_person(bare_session.conn, pid) is not None
    assert not bare_session.conn.in_transaction


def test_failure_while_updating_leaves_the_row_untouched(bare_session, monkeypatch):
    pid = people.create_person(bare_session, "דנה", phone="1")

    def failing(*_args, **_kwargs):
        raise Boom

    monkeypatch.setattr(bare_session, "record", failing)
    with pytest.raises(Boom):
        people.update_person(bare_session, pid, {"phone": "2"})
    assert people.get_person(bare_session.conn, pid)["phone"] == "1"


def test_services_compose_inside_an_outer_transaction(bare_session):
    """Nested use becomes a savepoint: rolling the outer transaction back undoes the people changes as well."""
    from researchmanager.database.connection import tx

    conn = bare_session.conn
    with pytest.raises(Boom), tx(conn):
        people.create_person(bare_session, "דנה")
        people.create_person(bare_session, "רון")
        raise Boom
    assert count(conn, "person") == 0 and audit(conn) == []


# ------------------------------------------------------------------------------------------------ read-only


MUTATORS = {
    "create_person": lambda s: people.create_person(s, "אדם"),
    "update_person": lambda s: people.update_person(s, 1, {"notes": "x"}),
    "set_notification_prefs": lambda s: people.set_notification_prefs(s, 1, {"channels": {"email": True}}),
    "archive_person": lambda s: people.archive_person(s, 1),
    "restore_person": lambda s: people.restore_person(s, 1),
    "delete_person": lambda s: people.delete_person(s, 1),
}


def public_mutators():
    return {
        name
        for name, fn in inspect.getmembers(people, inspect.isfunction)
        if fn.__module__ == people.__name__
        and not name.startswith("_")
        and next(iter(inspect.signature(fn).parameters), None) == "session"
    }


def test_every_public_mutator_is_covered_by_the_read_only_test():
    assert public_mutators() == set(MUTATORS)


def test_read_only_session_refuses_every_mutator(ro_session):
    audit_before = count(ro_session.conn, "audit_log")
    people_before = count(ro_session.conn, "person")
    for name, call in sorted(MUTATORS.items()):
        try:
            call(ro_session)
        except ReadOnlyWorkspace:
            continue
        pytest.fail(f"{name} did not refuse a read-only session")
    assert count(ro_session.conn, "audit_log") == audit_before
    assert count(ro_session.conn, "person") == people_before


def test_reads_work_in_a_read_only_session(ro_session):
    assert isinstance(people.list_people(ro_session.conn, include_archived=True, query="x"), list)
    assert people.get_person(ro_session.conn, 1) is None


def test_read_only_refusal_comes_before_validation(ro_session):
    with pytest.raises(ReadOnlyWorkspace):
        people.create_person(ro_session, "")  # would be 'required' in a writable session


def test_works_on_a_seeded_workspace(session):
    """The default seed must not interfere (it may or may not contain people)."""
    pid = people.create_person(session, "אדם ייחודי לבדיקה")
    assert pid in [r["id"] for r in people.list_people(session.conn)]
    people.archive_person(session, pid)
    assert pid not in [r["id"] for r in people.list_people(session.conn)]


# ------------------------------------------------------------------------------------------------ audit / catalog / semantics


def test_every_declared_operation_is_emitted_and_has_a_hebrew_label(bare_session):
    s = bare_session
    pid = people.create_person(s, "אדם")
    people.update_person(s, pid, {"notes": "x"})
    people.set_notification_prefs(s, pid, {"channels": {"email": True}})
    people.archive_person(s, pid)
    people.restore_person(s, pid)
    people.delete_person(s, pid)
    emitted = {r["operation"] for r in audit(s.conn)}
    assert emitted == set(people.AUDIT_OPERATIONS)
    for op in people.AUDIT_OPERATIONS:
        assert has_key(f"audit.op.{op}"), op
        assert t(f"audit.op.{op}").strip()


def test_every_error_code_raised_by_the_module_has_a_hebrew_message():
    source = Path(people.__file__).read_text(encoding="utf-8")
    codes = set(re.findall(r"ValidationError\(\s*\"([a-z_]+)\"", source))
    assert {"invalid_email", "invalid_notify", "in_use", "duplicate_name", "too_long"} <= codes
    for code in codes:
        assert has_key(f"error.{code}"), code
    assert ValidationError("invalid_email").user_message() == t("error.invalid_email")


def test_membership_is_not_access_there_is_no_login_or_permission_model(bare_session):
    columns = {r["name"] for r in bare_session.conn.execute("PRAGMA table_info(person)")}
    for forbidden in ("password", "login", "username", "token", "permission", "access", "secret"):
        assert not any(forbidden in c for c in columns), (forbidden, columns)
    for name in dir(people):
        if not name.startswith("_"):
            assert not re.search(r"login|password|permission|authenticat|grant|credential", name, re.I), name


def test_integrity_errors_do_not_leak_from_deletes(bare_session, monkeypatch):
    """A reference the count does not know about still ends as ``in_use`` (the DB restricts the delete)."""
    conn = bare_session.conn
    pid = people.create_person(bare_session, "דנה")
    project = new_project(bare_session)
    member(conn, "project_member", project, pid, "leader")
    monkeypatch.setattr(people, "person_references", lambda *_a, **_k: people.PersonReferences(
        person_id=pid, project_roles={}, task_roles={}, projects_total=0, projects_led=0, tasks_total=0,
        tasks_owned=0, steps_assigned=0, stages_owned=0, deliverables_owned=0, field_values=0))
    error = refuse("in_use", people.delete_person, bare_session, pid)
    assert isinstance(error.__cause__, sqlite3.IntegrityError)
    assert people.get_person(conn, pid) is not None


# ------------------------------------------------------------------------------------------------ text hygiene

RLM, LRM, ALM, ZWSP, ZWJ, ZWNJ, BOM, SHY = "‏", "‎", "؜", "​", "‍", "‌", "﻿", "­"
LRI, RLI, FSI, PDI = "⁦", "⁧", "⁨", "⁩"
LRE, RLE, PDF, LRO, RLO, WJ = "‪", "‫", "‬", "‭", "‮", "⁠"
INVISIBLE = [RLM, LRM, ALM, ZWSP, ZWJ, ZWNJ, BOM, SHY, LRI, RLI, FSI, PDI, LRE, RLE, PDF, LRO, RLO, WJ]
BLANK_GLYPHS = ["ㅤ", "ᅟ", "ᅠ", "ﾠ", "⠀"]


def stored(session, pid, column):
    return people.get_person(session.conn, pid)[column]


@pytest.mark.parametrize("char", INVISIBLE)
def test_every_invisible_format_character_is_removed_from_names_and_one_line_fields(bare_session, char):
    pid = people.create_person(
        bare_session, f"{char}דנה{char} לוי{char}", phone=f"{char}050{char}-123", department=f"מעבדה{char}",
        role_title=f"{char}חוקרת",
    )
    assert stored(bare_session, pid, "display_name") == "דנה לוי"
    assert (stored(bare_session, pid, "phone"), stored(bare_session, pid, "department")) == ("050-123", "מעבדה")
    assert stored(bare_session, pid, "role_title") == "חוקרת"
    assert stored(bare_session, pid, "name_norm") == store.norm("דנה לוי")


@pytest.mark.parametrize("text", [*INVISIBLE, *BLANK_GLYPHS, "".join(INVISIBLE), f" {ZWSP} ", f"{RLM}{RLM}", "ְִ"])
def test_a_name_with_nothing_visible_is_required(bare_session, text):
    refuse("required", people.create_person, bare_session, text)
    pid = people.create_person(bare_session, "דנה")
    refuse("required", people.update_person, bare_session, pid, {"display_name": text})
    assert stored(bare_session, pid, "display_name") == "דנה"


@pytest.mark.parametrize("text", [*INVISIBLE, *BLANK_GLYPHS, "".join(INVISIBLE), f" {ZWSP} ", "ְ"])
def test_optional_fields_with_nothing_visible_are_empty(bare_session, text):
    pid = people.create_person(bare_session, "דנה", phone="1", department="ד", role_title="ת", notes="ה")
    changes = {"phone": text, "department": text, "role_title": text, "notes": text}
    assert people.update_person(bare_session, pid, changes) is True
    row = people.get_person(bare_session.conn, pid)
    assert (row["phone"], row["department"], row["role_title"], row["notes"]) == (None, None, None, None)
    pid2 = people.create_person(bare_session, "רון", phone=text, department=text, role_title=text, notes=text)
    row = people.get_person(bare_session.conn, pid2)
    assert (row["phone"], row["department"], row["role_title"], row["notes"]) == (None, None, None, None)


def test_blank_looking_glyphs_between_words_become_a_space(bare_session):
    pid = people.create_person(bare_session, "דנהㅤלוי⠀כהן")
    assert stored(bare_session, pid, "display_name") == "דנה לוי כהן"


@pytest.mark.parametrize("variant", [
    f"דנה לוי{RLM}", f"{RLM}דנה לוי", f"{RLI}דנה לוי{PDI}", f"דנה{RLM} לוי", f"ד{ZWJ}נה ל{ZWNJ}וי", f"דנה{BOM} לוי",
    "דנהㅤלוי",
])
def test_invisible_characters_cannot_make_the_same_person_look_different(bare_session, variant):
    first = people.create_person(bare_session, "דנה לוי", email="d@example.org")
    refuse("duplicate_name", people.create_person, bare_session, variant, email="d@example.org")
    other = people.create_person(bare_session, "רון", email="d@example.org")
    refuse("duplicate_name", people.update_person, bare_session, other, {"display_name": variant})
    assert count(bare_session.conn, "person") == 2 and first != other


@pytest.mark.parametrize("char", INVISIBLE)
def test_emails_drop_invisible_characters_so_the_stored_address_is_deliverable(char):
    for pasted in (f"dana@example.org{char}", f"{char}dana@example.org", f"dana{char}@example.org",
                   f"{LRI}dana@example.org{PDI}", f"dana@exa{char}mple.org"):
        assert people.clean_email(pasted) == "dana@example.org"
    assert people.clean_email(char) is None
    assert people.clean_email(f" {char} ") is None


def test_an_address_pasted_with_bidi_marks_is_the_same_person_as_the_clean_one(bare_session):
    people.create_person(bare_session, "דנה", email="dana@example.org")
    refuse("duplicate_name", people.create_person, bare_session, "דנה", email=f"{LRI}DANA@example.org{PDI}")
    pid = people.create_person(bare_session, "דנה", email=f"dana{RLM}@example.com{RLM}")
    assert stored(bare_session, pid, "email") == "dana@example.com"


@pytest.mark.parametrize("bad", [
    "aㅤb@c.co", "a⠀@c.co", "a@bㅤ.co", "a\x7f@c.co", "a\x85@c.co", "a\x9f@c.co", "a\ud800@c.co",
    "a@c.co￾", "a￾@c.co", "a b@c.co", "a b@c.co",
])
def test_addresses_with_blank_control_or_unencodable_characters_are_invalid(bad):
    refuse("invalid_email", people.clean_email, bad)


@pytest.mark.parametrize("bad", [5, 1.5, b"a@b.co", ["a@b.co"], True])
def test_a_non_text_address_is_invalid_not_coerced(bad):
    refuse("invalid_email", people.clean_email, bad)


@pytest.mark.parametrize("junk", ["\ud800", "\udc80", "\ufffe", "\uffff", "\x00", "\x01", "\x1b", "\x7f", "\x9f"])
def test_unstorable_characters_are_refused_in_every_text_field_and_nothing_is_written(bare_session, junk):
    conn = bare_session.conn
    pid = people.create_person(bare_session, "דנה")
    audits = count(conn, "audit_log")
    for field in ("display_name", "phone", "department", "role_title", "notes"):
        value = f"x{junk}y"
        if field == "display_name":
            refuse("invalid_value", people.create_person, bare_session, value)
        else:
            refuse("invalid_value", people.create_person, bare_session, "אדם", **{field: value})
        refuse("invalid_value", people.update_person, bare_session, pid, {field: value})
        assert not conn.in_transaction
    refuse("invalid_email", people.create_person, bare_session, "אדם", email=f"a{junk}@b.co")
    refuse("invalid_email", people.update_person, bare_session, pid, {"email": f"a{junk}@b.co"})
    assert not conn.in_transaction
    assert count(conn, "audit_log") == audits and count(conn, "person") == 1
    assert people.get_person(conn, pid)["email"] is None


@pytest.mark.parametrize("bad", [5, 1.5, b"x", ["x"], True])
def test_non_text_values_are_refused_not_coerced_into_text(bare_session, bad):
    refuse("invalid_value", people.create_person, bare_session, bad)
    for field in ("phone", "department", "role_title", "notes"):
        refuse("invalid_value", people.create_person, bare_session, "דנה", **{field: bad})
    assert count(bare_session.conn, "person") == 0


def test_notes_keep_newline_and_tab_unify_line_breaks_and_drop_isolates_only(bare_session):
    raw = f"שורה א\r\nשורה ב\rשורה ג ד ה\tטאב {LRI}x@y.co{PDI} {RLM}סוף{LRM}"
    pid = people.create_person(bare_session, "דנה", notes=raw)
    assert stored(bare_session, pid, "notes") == f"שורה א\nשורה ב\nשורה ג\nד\nה\tטאב x@y.co {RLM}סוף{LRM}"
    # the bidi marks a Hebrew writer types on purpose survive; the display-only isolates do not (invariant 6)
    assert not any(ch in stored(bare_session, pid, "notes") for ch in (LRI, RLI, FSI, PDI))


@pytest.mark.parametrize("control", ["\x00", "\x07", "\x08", "\x0b", "\x0c", "\x0e", "\x1b", "\x1f", "\x7f", "\x80", "\x85", "\x9f"])
def test_notes_refuse_control_characters_that_an_office_export_cannot_hold(bare_session, control):
    refuse("invalid_value", people.create_person, bare_session, "דנה", notes=f"א{control}ב")
    pid = people.create_person(bare_session, "רון", notes="תקין")
    refuse("invalid_value", people.update_person, bare_session, pid, {"notes": f"א{control}ב"})
    assert stored(bare_session, pid, "notes") == "תקין"


def test_a_note_of_only_whitespace_and_invisible_characters_is_empty(bare_session):
    pid = people.create_person(bare_session, "דנה", notes=f" \n\t{ZWSP}{RLM} \n")
    assert stored(bare_session, pid, "notes") is None


def test_the_notes_limit_is_counted_after_cleaning(bare_session):
    pid = people.create_person(bare_session, "דנה", notes=("x" * people.NOTES_MAX) + RLI * 50 + "\r\n")
    assert len(stored(bare_session, pid, "notes")) == people.NOTES_MAX


# ------------------------------------------------------------------------------------------------ identity and search keys


def test_homonyms_are_told_apart_by_department_or_role_even_without_an_email(bare_session):
    s = bare_session
    chem = people.create_person(s, "דנה לוי", department="כימיה")
    phys = people.create_person(s, "דנה לוי", department="פיזיקה")
    boss = people.create_person(s, "דנה לוי", department="כימיה", role_title="ראש מעבדה")
    bare = people.create_person(s, "דנה לוי")
    assert len({chem, phys, boss, bare}) == 4
    # the same record again - in any spelling of the same values - is refused
    refuse("duplicate_name", people.create_person, s, "דָּנָה לֵוִי", department=" כִּימיה ")
    refuse("duplicate_name", people.create_person, s, "דנה לוי", department="כימיה", role_title="ראש  מעבדה")
    refuse("duplicate_name", people.create_person, s, "דנה לוי")
    # a change that makes two records identical is refused; a change that tells them apart is allowed
    refuse("duplicate_name", people.update_person, s, phys, {"department": "כימיה"})
    refuse("duplicate_name", people.update_person, s, boss, {"role_title": None})
    refuse("duplicate_name", people.update_person, s, bare, {"department": f"פיזיקה{RLM}"})
    assert people.update_person(s, bare, {"department": "ביולוגיה"}) is True
    assert people.create_person(s, "דנה לוי") != bare  # the freed identity can be taken again


def test_the_duplicate_rule_holds_for_restore_with_department_and_role(bare_session):
    s = bare_session
    first = people.create_person(s, "דנה לוי", department="כימיה", role_title="חוקרת")
    people.archive_person(s, first)
    second = people.create_person(s, "דנה לוי", department="כימיה", role_title="חוקרת")
    refuse("duplicate_name", people.restore_person, s, first)
    people.update_person(s, first, {"role_title": "חוקרת בכירה"})  # resolve through the archived row
    people.restore_person(s, first)
    assert {r["id"] for r in people.list_people(s.conn)} == {first, second}


def test_hebrew_quotes_and_dashes_fold_so_the_typed_and_the_typographic_name_are_the_same_person(bare_session):
    s = bare_session
    people.create_person(s, 'ד״ר דנה בן־דוד "מו״פ"')
    for variant in ['ד"ר דנה בן-דוד "מו"פ"', "ד״ר דנה בן‐דוד “מו״פ”", 'ד"ר דנה בן–דוד „מו״פ“']:
        refuse("duplicate_name", people.create_person, s, variant)
    assert stored(s, 1, "display_name") == 'ד״ר דנה בן־דוד "מו״פ"'  # shown as typed
    # a search typed on a Hebrew keyboard finds the typographic spelling, and the other way round
    assert [r["id"] for r in people.list_people(s.conn, query='ד"ר')] == [1]
    assert [r["id"] for r in people.list_people(s.conn, query="בן-דוד")] == [1]
    assert [r["id"] for r in people.list_people(s.conn, query="ד״ר בן־דוד")] == [1]
    assert people.list_people(s.conn, query="ד'ר") == []


def test_search_ignores_invisible_characters_in_the_query_and_in_the_text(bare_session):
    s = bare_session
    pid = people.create_person(s, "דנה לוי", email="dana@example.org", department="מעבדה")
    for query in (f"{LRI}dana@example.org{PDI}", f"dana@example.org{RLM}", f"{RLM}דנה", f"{RLI}דנה לוי{PDI}",
                  f"ד{ZWNJ}נה", f"מע{ZWSP}בדה"):
        assert [r["id"] for r in people.list_people(s.conn, query=query)] == [pid], query
    assert people.list_people(s.conn, query=f"{RLM}{LRM}") != []  # a query with nothing visible filters nothing


# ------------------------------------------------------------------------------------------------ audit minimises personal data


def audit_changes(conn, pid):
    return [(r["operation"], json.loads(r["changes_json"]) if r["changes_json"] else None) for r in audit(conn, pid)]


def test_the_audit_trail_records_that_contact_details_changed_but_never_their_value(bare_session):
    s = bare_session
    secret = {"email": "dana.private@example.org", "phone": "050-7654321", "notes": "הערה אישית רגישה"}
    pid = people.create_person(s, "דנה לוי", department="כימיה", role_title="חוקרת", **secret)
    people.update_person(s, pid, {"email": "dana.new@example.org"})
    people.update_person(s, pid, {"phone": "052-0000000", "notes": "הערה אחרת"})
    people.update_person(s, pid, {"email": None, "phone": ""})
    people.update_person(s, pid, {"display_name": "דנה לוי-כהן", "department": "פיזיקה"})
    people.set_notification_prefs(s, pid, {"channels": {"email": True}})
    people.archive_person(s, pid)
    people.restore_person(s, pid)
    people.delete_person(s, pid)
    raw = " ".join(r["changes_json"] or "" for r in audit(s.conn, pid))
    for value in ("dana.private", "dana.new", "example.org", "050-7654321", "052-0000000", "הערה אישית", "הערה אחרת"):
        assert value not in raw, value
    mark = people.AUDIT_WITHHELD
    by_op = audit_changes(s.conn, pid)
    assert by_op[0] == ("person_created", {
        "display_name": [None, "דנה לוי"], "department": [None, "כימיה"], "role_title": [None, "חוקרת"],
        "email": [None, mark], "phone": [None, mark], "notes": [None, mark],
    })
    assert by_op[1] == ("person_updated", {"email": [mark, mark]})  # changed, value withheld
    assert by_op[2] == ("person_updated", {"phone": [mark, mark], "notes": [mark, mark]})
    assert by_op[3] == ("person_updated", {"email": [mark, None], "phone": [mark, None]})  # cleared
    assert by_op[4] == ("person_updated", {"display_name": ["דנה לוי", "דנה לוי-כהן"], "department": ["כימיה", "פיזיקה"]})
    assert by_op[5][0] == "person_notifications_updated"
    assert by_op[-1] == ("person_deleted", None)


def test_a_change_that_only_touches_a_withheld_column_is_still_audited_and_a_noop_is_not(bare_session):
    s = bare_session
    pid = people.create_person(s, "דנה", email="a@example.org")
    assert people.update_person(s, pid, {"email": "A@example.org"}) is True  # different text: a real change
    assert people.update_person(s, pid, {"email": "A@example.org"}) is False
    assert ops(s.conn, pid) == ["person_created", "person_updated"]


def test_the_row_written_by_the_service_is_complete_and_stamped(bare_session):
    s = bare_session
    pid = people.create_person(s, "דנה", email="a@example.org", phone="1", department="ד", role_title="ת", notes="ה")
    row = people.get_person(s.conn, pid)
    assert (row["email"], row["phone"], row["department"], row["role_title"], row["notes"]) == (
        "a@example.org", "1", "ד", "ת", "ה")
    assert row["uid"] and row["created_at"] == row["updated_at"]
    people.update_person(s, pid, {"phone": "2"})
    after = people.get_person(s.conn, pid)
    assert after["phone"] == "2" and after["created_at"] == row["created_at"] and after["updated_at"] >= row["updated_at"]
    assert (after["email"], after["department"], after["notes"], after["uid"]) == ("a@example.org", "ד", "ה", row["uid"])


# ------------------------------------------------------------------------------------------------ references: current work


def project_field_reference(session, project_id, person_id):
    conn = session.conn
    wt = store.insert(session, "work_type", {"name": "סוג פרויקט", "name_norm": store.norm("סוג פרויקט")}, kind="work_type")
    fd = store.insert(
        session, "field_definition",
        {"work_type_id": wt, "key": "lead_f", "label": "אחראי", "data_type": "person"}, kind="field_definition",
    )
    conn.execute(
        "INSERT INTO project_field_value (project_id, field_id, v_person_id) VALUES (?, ?, ?)", (project_id, fd, person_id)
    )


def workflow_parts(conn):
    """A published workflow version with one stage and one deliverable definition: (version, stage, deliverable)."""
    q = conn.execute
    did = q(
        "INSERT INTO workflow_definition (uid, name, name_norm, created_at, updated_at) VALUES ('wd', 'w', 'w', ?, ?)",
        (NOW, NOW),
    ).lastrowid
    vid = q(
        "INSERT INTO workflow_version (uid, definition_id, version_no, status, created_at)"
        " VALUES ('wv', ?, 1, 'draft', ?)", (did, NOW),
    ).lastrowid
    sid = q(
        "INSERT INTO stage_def (uid, version_id, stage_key, name, is_initial) VALUES ('sd', ?, 'ab', 'א', 1)", (vid,)
    ).lastrowid
    ddef = q("INSERT INTO deliverable_def (uid, version_id, stage_id, name) VALUES ('dd', ?, ?, 'תוצר')", (vid, sid)).lastrowid
    q("UPDATE workflow_version SET status = 'published', published_at = ? WHERE id = ?", (NOW, vid))
    return vid, sid, ddef


def workflow_run(conn, parts, n, *, task_id=None, project_id=None, stage_owner=None, deliverable_owner=None):
    """A workflow instance on a task or a project, with its stage (and a deliverable) owned as given."""
    vid, sid, ddef = parts
    q = conn.execute
    inst = q(
        "INSERT INTO workflow_instance (uid, task_id, project_id, version_id, started_at, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)", (f"wi{n}", task_id, project_id, vid, NOW, NOW, NOW),
    ).lastrowid
    si = q(
        "INSERT INTO stage_instance (uid, instance_id, stage_def_id, stage_key, owner_person_id, created_at, updated_at)"
        " VALUES (?, ?, ?, 'ab', ?, ?, ?)", (f"si{n}", inst, sid, stage_owner, NOW, NOW),
    ).lastrowid
    if deliverable_owner is not None:
        q(
            "INSERT INTO deliverable_instance (uid, stage_instance_id, deliverable_def_id, owner_person_id,"
            " created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)", (f"di{n}", si, ddef, deliverable_owner, NOW, NOW),
        )


def test_the_current_work_view_leaves_out_everything_that_belongs_to_archived_work(bare_session):
    s = bare_session
    conn = s.conn
    pid = people.create_person(s, "דנה")
    live, old = new_task(s, "חי"), new_task(s, "ישן")
    old_project = new_project(s, "פרויקט ישן")
    store.insert(s, "step", {"task_id": live, "name": "צעד חי", "assignee_id": pid}, kind="step")
    removed = store.insert(s, "step", {"task_id": live, "name": "צעד שהוסר", "assignee_id": pid}, kind="step")
    store.update(s, "step", removed, {"removed_at": store.now()}, kind="step")
    store.insert(s, "step", {"task_id": old, "name": "צעד ישן", "assignee_id": pid}, kind="step")
    parts = workflow_parts(conn)
    workflow_run(conn, parts, 1, task_id=live, stage_owner=pid)
    workflow_run(conn, parts, 2, task_id=old, deliverable_owner=pid)
    workflow_run(conn, parts, 3, project_id=old_project, stage_owner=pid, deliverable_owner=pid)
    field_value_reference(s, old, pid)
    project_field_reference(s, old_project, pid)
    before = people.person_references(conn, pid, include_archived=False)
    assert (before.steps_assigned, before.stages_owned, before.deliverables_owned, before.field_values) == (2, 2, 2, 2)
    store.update(s, "task", old, {"archived_at": store.now()}, kind="task")
    store.update(s, "project", old_project, {"archived_at": store.now()}, kind="project")
    everything = people.person_references(conn, pid, include_archived=True)
    current = people.person_references(conn, pid, include_archived=False)
    # deletion looks at everything: removed steps and archived work still refer to the person
    assert (everything.steps_assigned, everything.stages_owned, everything.deliverables_owned) == (3, 2, 2)
    assert everything.field_values == 2 and everything.total_references == 9
    assert people.person_references(conn, pid).total_references == 9  # the default is "everything"
    # "current work" keeps only the live step of the live task and the stage of the live task
    assert (current.steps_assigned, current.stages_owned, current.deliverables_owned) == (1, 1, 0)
    assert current.field_values == 0
    refuse("in_use", people.delete_person, s, pid)


# ------------------------------------------------------------------------------------------------ references: every foreign key


@pytest.fixture
def later_phase_table(bare_session):
    """A table a later phase might add: an optional reference to person that the database would just null out."""
    bare_session.conn.execute(
        'CREATE TABLE "follow up" (id INTEGER PRIMARY KEY, "owner id" INTEGER REFERENCES person (id) ON DELETE SET NULL)'
    )
    return bare_session


def test_a_reference_added_by_a_later_phase_blocks_delete_and_is_reported(later_phase_table):
    s = later_phase_table
    conn = s.conn
    pid = people.create_person(s, "דנה")
    other = people.create_person(s, "רון")
    assert people.person_references(conn, pid).other_references == {}
    conn.execute('INSERT INTO "follow up" ("owner id") VALUES (?)', (pid,))
    conn.execute('INSERT INTO "follow up" ("owner id") VALUES (?)', (pid,))
    refs = people.person_references(conn, pid)
    assert refs.other_references == {"follow up.owner id": 2} and refs.total_references == 2
    assert people.person_references(conn, pid, include_archived=False).other_references == {"follow up.owner id": 2}
    assert people.person_references(conn, other).other_references == {}
    audits = count(conn, "audit_log")
    error = refuse("in_use", people.delete_person, s, pid)
    assert error.__cause__ is None  # refused by the check, not by a database error
    assert people.get_person(conn, pid) is not None and count(conn, "audit_log") == audits
    assert conn.execute('SELECT COUNT(*) FROM "follow up" WHERE "owner id" = ?', (pid,)).fetchone()[0] == 2
    conn.execute('DELETE FROM "follow up"')
    people.delete_person(s, pid)
    assert people.get_person(conn, pid) is None
    people.delete_person(s, other)  # nothing refers to the other person


def test_the_known_references_are_not_counted_twice_by_the_schema_scan(bare_session):
    conn = bare_session.conn
    pid = people.create_person(bare_session, "דנה")
    task = new_task(bare_session)
    store.insert(bare_session, "step", {"task_id": task, "name": "צעד", "assignee_id": pid}, kind="step")
    member(conn, "task_member", task, pid, "owner")
    refs = people.person_references(conn, pid)
    assert refs.other_references == {} and refs.total_references == 2


def test_the_schema_scan_finds_exactly_the_tables_the_counts_know_about(bare_session):
    rows = bare_session.conn.execute(people._PERSON_FOREIGN_KEYS_SQL).fetchall()
    assert {(r["tbl"], r["col"]) for r in rows} == set(people._COUNTED_FOREIGN_KEYS)


# ------------------------------------------------------------------------------------------------ the person page data


def due(session, table, row_id, day, **extra):
    store.update(session, table, row_id, {"current_due": day, **extra}, kind=table)


def test_person_work_lists_projects_and_tasks_with_ownership_told_apart(bare_session):
    s = bare_session
    conn = s.conn
    pid = people.create_person(s, "דנה")
    other = people.create_person(s, "רון")
    p_late = new_project(s, "פרויקט מאוחר")
    p_soon = new_project(s, "פרויקט קרוב")
    p_none = new_project(s, "פרויקט ללא מועד")
    p_other = new_project(s, "פרויקט של אחר")
    p_old = new_project(s, "פרויקט ישן")
    due(s, "project", p_late, "2026-09-01", state="in_progress", effort_planned_h=40, progress_pct=25.0)
    due(s, "project", p_soon, "2026-03-01")
    due(s, "project", p_old, "2026-01-01")
    member(conn, "project_member", p_late, pid, "reviewer")
    member(conn, "project_member", p_late, pid, "leader")
    member(conn, "project_member", p_soon, pid, "participant")
    member(conn, "project_member", p_none, pid, "observer")
    member(conn, "project_member", p_other, other, "leader")
    member(conn, "project_member", p_old, pid, "participant")
    store.update(s, "project", p_old, {"archived_at": store.now()}, kind="project")
    t_owned = new_task(s, "משימה בבעלותי", project_id=p_late)
    t_collab = new_task(s, "משימה משותפת", project_id=p_soon)
    t_both = new_task(s, "בעלים וגם בודק")
    t_old = new_task(s, "משימה ישנה")
    due(s, "task", t_owned, "2026-05-05", state="blocked", estimated_effort_h=8, progress_pct=50.0)
    due(s, "task", t_collab, "2026-04-04")
    member(conn, "task_member", t_owned, pid, "owner")
    member(conn, "task_member", t_collab, pid, "reviewer")
    member(conn, "task_member", t_collab, pid, "collaborator")
    member(conn, "task_member", t_both, pid, "reviewer")
    member(conn, "task_member", t_both, pid, "owner")
    member(conn, "task_member", t_old, pid, "owner")
    store.update(s, "task", t_old, {"archived_at": store.now()}, kind="task")

    work = people.person_work(conn, pid)
    assert [i.id for i in work.projects] == [p_soon, p_late, p_none]  # by due date, undated last, archived hidden
    assert [i.id for i in work.tasks] == [t_collab, t_owned, t_both]
    late = work.projects[1]
    assert (late.kind, late.title, late.state, late.current_due, late.effort_h, late.progress_pct) == (
        "project", "פרויקט מאוחר", "in_progress", "2026-09-01", 40.0, 25.0)
    assert late.roles == ("leader", "reviewer") and late.archived is False and late.parent_id is None
    assert work.tasks[0].roles == ("collaborator", "reviewer") and work.tasks[0].parent_id == p_soon
    assert work.tasks[1].roles == ("owner",) and work.tasks[1].state == "blocked" and work.tasks[1].effort_h == 8.0
    assert [i.id for i in work.projects_led] == [p_late]
    assert [i.id for i in work.projects_involved] == [p_soon, p_none]
    assert [i.id for i in work.tasks_owned] == [t_owned, t_both]
    assert [i.id for i in work.tasks_collaborative] == [t_collab]
    everything = people.person_work(conn, pid, include_archived=True)
    assert [i.id for i in everything.projects] == [p_soon, p_late, p_none, p_old]  # archived last
    assert [i.id for i in everything.tasks] == [t_collab, t_owned, t_both, t_old]
    assert everything.projects[-1].archived is True and everything.tasks[-1].archived is True
    assert people.person_work(conn, other).tasks == () and [i.id for i in people.person_work(conn, other).projects] == [p_other]


def test_person_work_agrees_with_the_reference_counts(bare_session):
    s = bare_session
    conn = s.conn
    pid = people.create_person(s, "דנה")
    for i in range(4):
        project = new_project(s, f"פ{i}")
        member(conn, "project_member", project, pid, "leader" if i % 2 else "observer")
        if i == 3:
            member(conn, "project_member", project, pid, "participant")
        task = new_task(s, f"מ{i}", project_id=project)
        member(conn, "task_member", task, pid, "owner" if i < 2 else "collaborator")
    store.update(s, "task", task, {"archived_at": store.now()}, kind="task")
    for include in (True, False):
        work = people.person_work(conn, pid, include_archived=include)
        refs = people.person_references(conn, pid, include_archived=include)
        assert (len(work.projects), len(work.projects_led)) == (refs.projects_total, refs.projects_led)
        assert (len(work.tasks), len(work.tasks_owned)) == (refs.tasks_total, refs.tasks_owned)


def test_person_work_of_an_unknown_or_idle_person(bare_session):
    pid = people.create_person(bare_session, "דנה")
    work = people.person_work(bare_session.conn, pid)
    assert work.projects == () and work.tasks == () and work.tasks_owned == () and work.projects_led == ()
    refuse("entity_not_found", people.person_work, bare_session.conn, 12345)


def test_person_work_reads_in_a_read_only_session(ro_session):
    refuse("entity_not_found", people.person_work, ro_session.conn, 1)


# ------------------------------------------------------------------------------------------------ role labels


def test_the_labels_of_the_roles_a_person_page_distinguishes_are_all_different():
    from researchmanager.core.constants import PROJECT_ROLES, TASK_ROLES

    project_labels = [t(f"people.role.{role}") for role in PROJECT_ROLES]
    task_labels = [t(f"people.role.{role}") for role in TASK_ROLES]
    assert len(set(project_labels)) == len(PROJECT_ROLES) and len(set(task_labels)) == len(TASK_ROLES)
    # a project's participant and a task's collaborator are different roles and read differently
    assert t("people.role.participant") != t("people.role.collaborator")
    assert has_key("people.audit_withheld") and t("people.audit_withheld").strip()
