"""Workflow definitions: drafts, versions, publishing, validation, diffs (the builder side of the generic engine).

Every definition here is built through the public service API (no seeding): that is the proof that the engine is
generic. See tests/helpers_workflow.py for the 8-stage experiment shape and the 7-stage lifecycle shape.
"""

from __future__ import annotations

import hashlib
import random
import re
import sqlite3
import sys
from types import SimpleNamespace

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

from researchmanager.core import store
from researchmanager.core import workflow_defs as wd
from researchmanager.core import workspace as ws
from researchmanager.core import worktypes as wt
from researchmanager.core.workflow_defs_text import (
    display_text,
    is_blank,
    looks_like_resource,
    name_key,
    positive_finite,
    strip_invisible,
)
from researchmanager.errors import ReadOnlyWorkspace, ValidationError
from researchmanager.i18n import t
from researchmanager.i18n.he import STRINGS


@pytest.fixture
def s(bare_session):
    """Writable session on an unseeded workspace (exact counts, no name collisions with shipped templates)."""
    return bare_session


def refuses(code: str, fn, *args, **kwargs) -> ValidationError:
    with pytest.raises(ValidationError) as err:
        fn(*args, **kwargs)
    assert err.value.code == code, (err.value.code, err.value.detail)
    return err.value


def linear(s, n: int = 3, name: str = "תהליך בדיקה"):
    """Published-able chain; returns (version_id, [stage ids in order])."""
    built = make_linear(s, name, tuple(f"שלב {i}" for i in range(1, n + 1)))
    return built.version_id, list(built.stages.values())


def keys(conn, version_id: int) -> list[str]:
    return [st.stage_key for st in wd.describe_version(conn, version_id).stages]


def positions(conn, version_id: int) -> list[int]:
    return [st.position for st in wd.describe_version(conn, version_id).stages]


def content(conn, version_id: int):
    """Everything about a version except ids/uids/version ids (to compare versions or definitions)."""
    d = wd.describe_version(conn, version_id)
    stages = [
        (
            st.stage_key, st.name, st.description, st.position, st.is_optional, st.is_initial, st.is_terminal,
            st.duration_days, st.duration_basis, st.owner_label, st.reviewer_label, st.entry_criteria,
            st.exit_criteria, st.require_steps_done, st.color,
            tuple((g.kind, g.applies_on, g.name, g.description, g.allow_override, g.approver_label, g.position) for g in st.gates),
            tuple((x.name, x.description, x.required, x.position) for x in st.deliverables),
            tuple((x.name, x.description, x.weight, x.position) for x in st.step_templates),
            tuple((f.field_id, f.field_key) for f in st.required_fields),
        )
        for st in d.stages
    ]
    transitions = [(x.from_key, x.to_key, x.kind, x.label, x.requires_reason, x.position) for x in d.transitions]
    return stages, transitions


# ================================================================================================== definitions


def test_create_definition_makes_definition_and_empty_draft(s):
    did = wd.create_definition(s, "  תהליך חדש  ", "תיאור\r\nשורה שנייה")
    info = wd.get_definition(s.conn, did)
    assert info.name == "תהליך חדש" and info.description == "תיאור\nשורה שנייה"
    assert not info.is_builtin and not info.archived and len(info.uid) == 32
    assert info.published_version_id is None and info.published_version_no is None
    assert info.version_count == 1 and info.instance_count == 0
    draft = wd.draft_version(s.conn, did)
    assert draft is not None and draft.id == info.draft_version_id
    assert (draft.version_no, draft.status, draft.based_on_version_id, draft.published_at) == (1, "draft", None, None)
    assert wd.describe_version(s.conn, draft.id).stages == ()
    assert audit_ops(s.conn)[-2:] == ["workflow_created", "workflow_draft_created"]


def test_builtin_flag_is_stored(s):
    did = wd.create_definition(s, "דוגמה מובנית", is_builtin=True)
    assert wd.get_definition(s.conn, did).is_builtin


@pytest.mark.parametrize(
    "value, code",
    [
        ("", "required"), ("   ", "required"), (None, "required"), ("x" * 201, "too_long"),
        ("a\x00b", "invalid_value"), ("a\nb", "invalid_value"), ("a\tb", "invalid_value"),
        ("a‮b", "invalid_value"), ("a\ud800b", "invalid_value"), (5, "invalid_value"), (["x"], "invalid_value"),
    ],
)
def test_definition_name_rules(s, value, code):
    before = row_counts(s.conn)
    refuses(code, wd.create_definition, s, value)
    assert row_counts(s.conn) == before


def test_definition_name_boundary_and_isolates_stripped(s):
    assert wd.get_definition(s.conn, wd.create_definition(s, "x" * 200)).name == "x" * 200
    did = wd.create_definition(s, "⁦ניסוי⁩")  # display-only isolates are never stored
    assert wd.get_definition(s.conn, did).name == "ניסוי"


def test_definition_description_rules(s):
    refuses("too_long", wd.create_definition, s, "א", "x" * 5001)
    refuses("invalid_value", wd.create_definition, s, "ב", "bad\x00text")
    assert wd.get_definition(s.conn, wd.create_definition(s, "ג", "שורה\tעם טאב\nושורה")).description == "שורה\tעם טאב\nושורה"
    assert wd.get_definition(s.conn, wd.create_definition(s, "ד", "   ")).description is None


def test_names_are_unique_among_live_definitions_ignoring_case_niqqud_and_spaces(s):
    wd.create_definition(s, "Alpha")
    wd.create_definition(s, "ניסוי")
    for clash in ("ALPHA ", "alpha", "נִיסּוּי", "  ניסוי"):
        refuses("duplicate_name", wd.create_definition, s, clash)


def test_archived_name_can_be_reused_but_restore_then_conflicts(s):
    first = wd.create_definition(s, "תהליך")
    wd.archive_definition(s, first)
    second = wd.create_definition(s, "תהליך")  # allowed: only live names are unique
    refuses("duplicate_name", wd.restore_definition, s, first)
    assert wd.get_definition(s.conn, first).archived
    wd.archive_definition(s, second)
    wd.restore_definition(s, first)
    assert not wd.get_definition(s.conn, first).archived
    refuses("duplicate_name", wd.restore_definition, s, second)


def test_rename_and_describe(s):
    a = wd.create_definition(s, "א")
    b = wd.create_definition(s, "ב")
    assert wd.rename_definition(s, a, "א חדש") == {"name": ("א", "א חדש")}
    assert wd.get_definition(s.conn, a).name == "א חדש"
    refuses("duplicate_name", wd.rename_definition, s, a, "ב")
    assert wd.rename_definition(s, b, "ב ") == {}  # unchanged after trimming: no write, no audit
    wd.rename_definition(s, b, "ב")
    assert wd.update_definition(s, a, description="תיאור") == {"description": (None, "תיאור")}
    assert wd.update_definition(s, a, description=None) == {"description": ("תיאור", None)}
    wd.update_definition(s, a, name="א", description="x")  # both at once
    assert wd.get_definition(s.conn, a).name == "א"
    refuses("required", wd.update_definition, s, a, name=" ")
    refuses("entity_not_found", wd.update_definition, s, 9999, name="x")


def test_rename_to_other_case_of_its_own_name_is_allowed(s):
    did = wd.create_definition(s, "alpha")
    wd.rename_definition(s, did, "ALPHA")
    assert wd.get_definition(s.conn, did).name == "ALPHA"


def test_renaming_an_archived_definition_skips_the_live_name_check(s):
    live = wd.create_definition(s, "חי")
    old = wd.create_definition(s, "ישן")
    wd.archive_definition(s, old)
    wd.rename_definition(s, old, "חי")  # archived rows are not part of the live-name index
    refuses("duplicate_name", wd.restore_definition, s, old)
    assert wd.get_definition(s.conn, live).name == "חי"


def test_archive_restore_and_listing(s):
    a = wd.create_definition(s, "ב")
    b = wd.create_definition(s, "א")
    assert [d.name for d in wd.list_definitions(s.conn)] == ["א", "ב"]  # ordered by normalized name
    wd.archive_definition(s, a)
    wd.archive_definition(s, a)  # idempotent: no second audit row
    assert audit_ops(s.conn, "workflow_definition").count("workflow_archived") == 1
    assert [d.id for d in wd.list_definitions(s.conn)] == [b]
    assert {d.id for d in wd.list_definitions(s.conn, include_archived=True)} == {a, b}
    assert wd.get_definition(s.conn, a).archived_at is not None
    wd.restore_definition(s, a)
    wd.restore_definition(s, a)  # idempotent
    assert audit_ops(s.conn, "workflow_definition").count("workflow_restored") == 1
    assert {d.id for d in wd.list_definitions(s.conn)} == {a, b}


def test_archived_definition_cannot_be_edited_or_published(s):
    version_id, ids = linear(s)
    did = wd.get_version(s.conn, version_id).definition_id
    wd.archive_definition(s, did)
    refuses("wf_definition_archived", wd.add_stage, s, version_id, "חדש")
    refuses("wf_definition_archived", wd.update_stage, s, ids[0], name="x")
    refuses("wf_definition_archived", wd.ensure_draft, s, did)
    refuses("wf_definition_archived", wd.publish_draft, s, did)
    wd.restore_definition(s, did)
    wd.add_stage(s, version_id, "חדש")  # editable again, nothing was lost


def test_missing_ids_are_reported_cleanly(s):
    for fn, args in [
        (wd.get_definition, (9999,)), (wd.get_version, (9999,)), (wd.describe_version, (9999,)),
        (wd.list_versions, (9999,)), (wd.validate_draft, (9999,)),
    ]:
        refuses("entity_not_found", fn, s.conn, *args)
    refuses("entity_not_found", wd.archive_definition, s, 9999)
    refuses("entity_not_found", wd.ensure_draft, s, 9999)
    refuses("entity_not_found", wd.publish_draft, s, 9999)
    refuses("entity_not_found", wd.add_stage, s, 9999, "x")


# ================================================================================================== versions


def test_ensure_draft_is_idempotent_and_empty_for_new_definition(s):
    did = wd.create_definition(s, "א")
    first = wd.ensure_draft(s, did)
    assert wd.ensure_draft(s, did) == first
    assert [v.status for v in wd.list_versions(s.conn, did)] == ["draft"]


def test_sequential_versions_publish_and_retire(s):
    built = make_linear(s, "מחזור")
    did, v1 = built.definition_id, built.version_id
    assert wd.latest_published(s.conn, did) is None
    assert wd.publish_draft(s, did, notes="גרסה ראשונה") == v1
    published = wd.get_version(s.conn, v1)
    assert (published.status, published.version_no, published.notes) == ("published", 1, "גרסה ראשונה")
    assert published.published_at is not None
    refuses("wf_no_draft", wd.publish_draft, s, did)
    v2 = wd.ensure_draft(s, did)
    assert wd.get_version(s.conn, v2).version_no == 2 and wd.get_version(s.conn, v2).based_on_version_id == v1
    assert wd.publish_draft(s, did) == v2
    v3 = wd.ensure_draft(s, did)
    wd.publish_draft(s, did)
    versions = wd.list_versions(s.conn, did)
    assert [(v.version_no, v.status) for v in versions] == [(1, "retired"), (2, "retired"), (3, "published")]
    assert wd.latest_published(s.conn, did).id == v3
    assert wd.get_version(s.conn, v3).based_on_version_id == v2
    info = wd.get_definition(s.conn, did)
    assert (info.published_version_id, info.published_version_no, info.version_count, info.draft_version_id) == (v3, 3, 3, None)
    assert audit_ops(s.conn, "workflow_version").count("workflow_retired") == 2


def test_discard_draft_removes_only_the_draft_and_reuses_its_number(s):
    built = build_experiments(s, publish=True)
    did = built.definition_id
    v2 = wd.ensure_draft(s, did)
    before = content(s.conn, built.version_id)
    wd.discard_draft(s, did)
    assert wd.draft_version(s.conn, did) is None
    assert content(s.conn, built.version_id) == before
    for table in ("stage_def", "transition_def", "gate_def", "deliverable_def", "step_template"):
        left = s.conn.execute("SELECT COUNT(*) FROM " + table + " WHERE version_id = ?", (v2,)).fetchone()[0]
        assert left == 0, table
    assert s.conn.execute("SELECT COUNT(*) FROM stage_required_field WHERE stage_id NOT IN (SELECT id FROM stage_def)").fetchone()[0] == 0
    refuses("wf_no_draft", wd.discard_draft, s, did)
    assert wd.get_version(s.conn, wd.ensure_draft(s, did)).version_no == 2  # sequential, no gap
    assert audit_ops(s.conn, "workflow_version").count("workflow_draft_discarded") == 1


def test_discarding_the_only_draft_of_a_new_definition_then_ensure_creates_an_empty_one(s):
    did = wd.create_definition(s, "א")
    wd.add_stage(s, wd.ensure_draft(s, did), "שלב")
    wd.discard_draft(s, did)
    assert wd.get_definition(s.conn, did).version_count == 0
    fresh = wd.ensure_draft(s, did)
    assert wd.describe_version(s.conn, fresh).stages == () and wd.get_version(s.conn, fresh).version_no == 1


def test_draft_notes_and_publish_notes(s):
    built = make_linear(s, "א")
    wd.set_draft_notes(s, built.version_id, "  הערה\nשורה  ")
    assert wd.get_version(s.conn, built.version_id).notes == "הערה\nשורה"
    wd.publish_draft(s, built.definition_id)  # keeps the draft's notes when none is given
    assert wd.get_version(s.conn, built.version_id).notes == "הערה\nשורה"
    refuses("wf_version_not_draft", wd.set_draft_notes, s, built.version_id, "x")
    v2 = wd.ensure_draft(s, built.definition_id)
    refuses("invalid_value", wd.set_draft_notes, s, v2, "bad\x00")
    wd.publish_draft(s, built.definition_id, notes=None)  # explicit None clears
    assert wd.get_version(s.conn, v2).notes is None


def test_clone_is_a_faithful_deep_copy_with_stable_keys_and_lineage(s):
    built = build_experiments(s, publish=True)
    v2 = wd.ensure_draft(s, built.definition_id)
    assert v2 != built.version_id
    assert content(s.conn, v2) == content(s.conn, built.version_id)
    old, new = wd.describe_version(s.conn, built.version_id), wd.describe_version(s.conn, v2)
    assert old.stage_keys() == new.stage_keys() == tuple(built.stages)  # keys preserved, in order
    for a, b in zip(old.stages, new.stages, strict=True):
        assert a.id != b.id and a.uid != b.uid and b.version_id == v2
        for x, y in zip((*a.gates, *a.deliverables, *a.step_templates), (*b.gates, *b.deliverables, *b.step_templates), strict=True):
            assert x.id != y.id and x.uid != y.uid and x.lineage == y.lineage
    assert [x.lineage for x in old.transitions] == [x.lineage for x in new.transitions]
    assert {x.id for x in old.transitions}.isdisjoint({x.id for x in new.transitions})
    # nothing of the new draft is shared with the published version
    assert s.conn.execute("SELECT COUNT(*) FROM stage_def WHERE version_id IN (?, ?)", (built.version_id, v2)).fetchone()[0] == 16
    assert wd.diff_versions(s.conn, built.version_id, v2).is_empty


def test_clone_lineage_survives_many_generations(s):
    built = build_lifecycle(s, publish=True)
    first = wd.describe_version(s.conn, built.version_id)
    version = built.version_id
    for _ in range(3):
        wd.ensure_draft(s, built.definition_id)
        version = wd.publish_draft(s, built.definition_id)
    last = wd.describe_version(s.conn, version)
    assert last.version.version_no == 4
    for a, b in zip(first.stages, last.stages, strict=True):
        assert [g.lineage for g in a.gates] == [g.lineage for g in b.gates]
        assert [d.lineage for d in a.deliverables] == [d.lineage for d in b.deliverables]
        assert [x.lineage for x in a.step_templates] == [x.lineage for x in b.step_templates]
    assert len({g.uid for st in last.stages for g in st.gates}) == sum(len(st.gates) for st in last.stages)


def test_editing_a_draft_never_touches_the_published_version(s):
    built = build_experiments(s, publish=True)
    before = content(s.conn, built.version_id)
    v2 = wd.ensure_draft(s, built.definition_id)
    stage = stage_by_key(s.conn, v2, "execute")
    wd.update_stage(s, stage, name="שם חדש", duration_days=99)
    wd.add_gate(s, stage, "שער חדש")
    wd.remove_stage(s, stage_by_key(s.conn, v2, "analyze"))
    assert content(s.conn, built.version_id) == before
    assert content(s.conn, v2) != before


def test_generated_stage_keys_are_never_reassigned_across_versions(s):
    built = make_linear(s, "מפתחות", ("א", "ב", "ג"), publish=True)  # stage_1..stage_3 published
    v2 = wd.ensure_draft(s, built.definition_id)
    wd.remove_stage(s, stage_by_key(s.conn, v2, "stage_3"))
    fresh = wd.add_stage(s, v2, "חדש")
    assert s.conn.execute("SELECT stage_key FROM stage_def WHERE id = ?", (fresh,)).fetchone()[0] == "stage_4"
    wd.add_transition(s, stage_by_key(s.conn, v2, "stage_2"), fresh)
    wd.update_stage(s, fresh, is_terminal=True)
    wd.publish_draft(s, built.definition_id)
    v3 = wd.ensure_draft(s, built.definition_id)
    wd.remove_stage(s, stage_by_key(s.conn, v3, "stage_4"))
    again = wd.add_stage(s, v3, "עוד אחד")
    assert s.conn.execute("SELECT stage_key FROM stage_def WHERE id = ?", (again,)).fetchone()[0] == "stage_5"


def test_keys_of_stages_that_were_never_published_may_be_reused(s):
    did = wd.create_definition(s, "טיוטה")
    version = wd.ensure_draft(s, did)
    a = wd.add_stage(s, version, "א")
    b = wd.add_stage(s, version, "ב")
    wd.remove_stage(s, b)
    c = wd.add_stage(s, version, "ג")
    assert [r[0] for r in s.conn.execute("SELECT stage_key FROM stage_def WHERE id IN (?, ?)", (a, c))] == ["stage_1", "stage_2"]


# ================================================================================================== stages


def test_first_stage_is_initial_and_the_flag_moves(s):
    v = wd.ensure_draft(s, wd.create_definition(s, "א"))
    wd.add_stage(s, v, "א")
    b = wd.add_stage(s, v, "ב")
    assert [x.is_initial for x in wd.describe_version(s.conn, v).stages] == [True, False]
    wd.update_stage(s, b, is_initial=True)
    assert [x.is_initial for x in wd.describe_version(s.conn, v).stages] == [False, True]
    c = wd.add_stage(s, v, "ג", is_initial=True)  # adding with the flag moves it as well
    assert [x.stage_key for x in wd.describe_version(s.conn, v).stages if x.is_initial] == ["stage_3"]
    wd.update_stage(s, c, is_initial=False)
    assert not any(x.is_initial for x in wd.describe_version(s.conn, v).stages)
    refuses("invalid_value", wd.update_stage, s, c, is_initial="yes")
    refuses("invalid_value", wd.add_stage, s, v, "ד", is_initial=1)


def test_explicitly_not_initial_first_stage_stays_not_initial(s):
    v = wd.ensure_draft(s, wd.create_definition(s, "ב"))
    wd.add_stage(s, v, "א", is_initial=False)
    assert not wd.describe_version(s.conn, v).stages[0].is_initial


def test_stage_key_generation_and_explicit_keys(s):
    did = wd.create_definition(s, "א")
    v = wd.ensure_draft(s, did)
    ids = [wd.add_stage(s, v, f"שלב {i}") for i in range(3)]
    assert keys(s.conn, v) == ["stage_1", "stage_2", "stage_3"]
    wd.add_stage(s, v, "מפתח מותאם", stage_key="my_stage_9")
    wd.add_stage(s, v, "אחרי", stage_key=None)
    assert keys(s.conn, v)[-2:] == ["my_stage_9", "stage_4"]
    assert len(ids) == 3


@pytest.mark.parametrize("bad", ["", "a", "1abc", "Abc", "a-b", "a b", "x" * 65, "é", "_a", "a\n", 5, ["a"]])
def test_invalid_explicit_stage_keys_are_refused(s, bad):
    v = wd.ensure_draft(s, wd.create_definition(s, "א"))
    refuses("wf_bad_stage_key", wd.add_stage, s, v, "שלב", stage_key=bad)
    assert wd.describe_version(s.conn, v).stages == ()


def test_stage_key_boundary_and_duplicates(s):
    v = wd.ensure_draft(s, wd.create_definition(s, "א"))
    wd.add_stage(s, v, "ארוך", stage_key="a" + "b" * 63)  # 64 characters is allowed
    wd.add_stage(s, v, "קצר", stage_key="zz")
    refuses("wf_stage_key_taken", wd.add_stage, s, v, "כפול", stage_key="zz")
    other = wd.ensure_draft(s, wd.create_definition(s, "ב"))
    wd.add_stage(s, other, "אותו מפתח בגרסה אחרת", stage_key="zz")  # keys are per version


@pytest.mark.parametrize(
    "field, value",
    [
        ("duration_days", 0), ("duration_days", 1), ("duration_days", 36500), ("duration_days", None),
        ("duration_basis", "calendar"), ("duration_basis", "workdays"),
        ("is_optional", True), ("is_terminal", True), ("require_steps_done", True),
        ("owner_label", "חוקר ראשי"), ("reviewer_label", "x" * 200), ("owner_label", None),
        ("entry_criteria", "שורה 1\nשורה 2"), ("exit_criteria", "t" * 5000), ("description", "תיאור"),
        ("color", "#AaBb09"),
    ],
)
def test_valid_stage_attributes_are_stored(s, field, value):
    v = wd.ensure_draft(s, wd.create_definition(s, "א"))
    stage = wd.add_stage(s, v, "שלב", **{field: value})
    got = getattr(wd.describe_version(s.conn, v).stages[0], field)
    assert got == (value.lower() if field == "color" else value)
    stage2 = wd.add_stage(s, v, "שני")
    wd.update_stage(s, stage2, **{field: value})
    assert getattr(wd.describe_version(s.conn, v).stages[1], field) == got
    assert stage


@pytest.mark.parametrize(
    "field, value, code",
    [
        ("duration_days", -1, "invalid_value"), ("duration_days", 36501, "invalid_value"),
        ("duration_days", 1.5, "invalid_value"), ("duration_days", True, "invalid_value"),
        ("duration_days", "3", "invalid_value"),
        ("duration_basis", "hours", "invalid_value"), ("duration_basis", None, "invalid_value"),
        ("is_optional", "yes", "invalid_value"), ("is_optional", 1, "invalid_value"), ("is_terminal", None, "invalid_value"),
        ("require_steps_done", 0, "invalid_value"),
        ("owner_label", "x" * 201, "too_long"), ("reviewer_label", "a\nb", "invalid_value"),
        ("entry_criteria", "x" * 5001, "too_long"), ("exit_criteria", "bad\x00", "invalid_value"),
        ("description", 5, "invalid_value"),
        ("color", "red", "invalid_value"), ("color", "#12345", "invalid_value"), ("color", "#GGGGGG", "invalid_value"),
        ("color", 5, "invalid_value"),
        ("name", "", "required"), ("name", "x" * 201, "too_long"),
    ],
)
def test_invalid_stage_attributes_are_refused_without_writing(s, field, value, code):
    v = wd.ensure_draft(s, wd.create_definition(s, "א"))
    stage = wd.add_stage(s, v, "שלב קיים")
    before = row_counts(s.conn)
    if field == "name":
        refuses(code, wd.add_stage, s, v, value)
    else:
        refuses(code, wd.add_stage, s, v, "חדש", **{field: value})
    refuses(code, wd.update_stage, s, stage, **{field: value})
    assert row_counts(s.conn) == before


def test_add_stage_position_and_dense_renumbering(s):
    v = wd.ensure_draft(s, wd.create_definition(s, "א"))
    a, b, c = (wd.add_stage(s, v, n) for n in "אבג")
    d = wd.add_stage(s, v, "ד", position=1)
    e = wd.add_stage(s, v, "ה", position=3)
    f = wd.add_stage(s, v, "ו", position=6)  # == count + 1: append
    names = [x.name for x in wd.describe_version(s.conn, v).stages]
    assert names == ["ד", "א", "ה", "ב", "ג", "ו"]
    assert positions(s.conn, v) == [1, 2, 3, 4, 5, 6]
    for bad in (0, 8, -1, True, "1", 2.0, None.__class__):
        refuses("invalid_value", wd.add_stage, s, v, "x", position=bad)
    assert {a, b, c, d, e, f}


def test_update_stage_returns_changes_and_validates_field_names(s):
    v = wd.ensure_draft(s, wd.create_definition(s, "א"))
    stage = wd.add_stage(s, v, "ישן")
    assert wd.update_stage(s, stage, name="חדש", duration_days=5) == {"name": ("ישן", "חדש"), "duration_days": (None, 5)}
    assert wd.update_stage(s, stage) == {} and wd.update_stage(s, stage, name="חדש") == {}
    for forbidden in ({"stage_key": "x"}, {"position": 2}, {"version_id": 1}, {"nonsense": 1}):
        with pytest.raises(ValueError):
            wd.update_stage(s, stage, **forbidden)
    refuses("entity_not_found", wd.update_stage, s, 9999, name="x")
    assert audit_ops(s.conn, "stage_def").count("workflow_stage_updated") == 1


def test_move_stage(s):
    v = wd.ensure_draft(s, wd.create_definition(s, "א"))
    a, b, c, d = (wd.add_stage(s, v, n) for n in "אבגד")
    wd.move_stage(s, d, 1)
    assert [x.stage_key for x in wd.describe_version(s.conn, v).stages] == ["stage_4", "stage_1", "stage_2", "stage_3"]
    wd.move_stage(s, d, 4)
    wd.move_stage(s, b, 1)
    assert [x.stage_key for x in wd.describe_version(s.conn, v).stages] == ["stage_2", "stage_1", "stage_3", "stage_4"]
    assert positions(s.conn, v) == [1, 2, 3, 4]
    marker = len(audit_ops(s.conn))
    wd.move_stage(s, b, 1)  # already there: nothing written
    assert len(audit_ops(s.conn)) == marker
    for bad in (0, 5, -2, True, "2", 1.0):
        refuses("invalid_value", wd.move_stage, s, b, bad)
    refuses("entity_not_found", wd.move_stage, s, 9999, 1)
    assert audit_ops(s.conn, "stage_def").count("workflow_stage_moved") == 3 and {a, c}


def test_remove_stage_cascades_and_compacts(s):
    built = build_experiments(s)
    v = built.version_id
    ids = built.stages
    before = row_counts(s.conn)
    wd.remove_stage(s, ids["execute"])
    after = row_counts(s.conn)
    assert after["stage_def"] == before["stage_def"] - 1
    assert after["gate_def"] == before["gate_def"] - 1 and after["deliverable_def"] == before["deliverable_def"] - 2
    assert after["step_template"] == before["step_template"] - 2
    assert after["stage_required_field"] == before["stage_required_field"] - 1
    assert after["transition_def"] < before["transition_def"]
    assert not any(ids["execute"] in (r["from_stage_id"], r["to_stage_id"]) for r in s.conn.execute("SELECT * FROM transition_def"))
    assert positions(s.conn, v) == list(range(1, 8))
    assert keys(s.conn, v) == [k for k in ids if k != "execute"]
    assert audit_ops(s.conn, "stage_def")[-1] == "workflow_stage_removed"
    refuses("entity_not_found", wd.remove_stage, s, ids["execute"])


def test_removing_the_initial_stage_leaves_none_and_validation_says_so(s):
    v, ids = linear(s)
    wd.remove_stage(s, ids[0])
    assert not any(x.is_initial for x in wd.describe_version(s.conn, v).stages)
    assert "no_initial_stage" in {p.code for p in wd.validate_draft(s.conn, v)}


@pytest.mark.parametrize(
    "limit_key, adder",
    [
        ("stages", lambda s, ctx, i: wd.add_stage(s, ctx.version, f"ש{i}")),
        ("gates", lambda s, ctx, i: wd.add_gate(s, ctx.stage, f"ג{i}")),
        ("deliverables", lambda s, ctx, i: wd.add_deliverable(s, ctx.stage, f"ת{i}")),
        ("step_templates", lambda s, ctx, i: wd.add_step_template(s, ctx.stage, f"צ{i}")),
    ],
)
def test_practical_limits(s, monkeypatch, limit_key, adder):
    v, ids = linear(s, 2)
    ctx = SimpleNamespace(version=v, stage=ids[0])
    monkeypatch.setitem(wd.LIMITS, limit_key, 4)
    existing = 2 if limit_key == "stages" else 0
    for i in range(wd.LIMITS[limit_key] - existing):
        adder(s, ctx, i)
    err = refuses("wf_limit_reached", adder, s, ctx, 99)
    assert err.params["limit"] == wd.LIMITS[limit_key]
    assert "(" + str(wd.LIMITS[limit_key]) + ")" in err.user_message()


def test_transition_limit(s, monkeypatch):
    v, (a, b, c, d) = linear(s, 4)  # 3 advance transitions
    monkeypatch.setitem(wd.LIMITS, "transitions", 5)
    wd.add_transition(s, a, a, "rework")
    wd.add_transition(s, b, b, "rework")
    err = refuses("wf_limit_reached", wd.add_transition, s, c, c, "rework")
    assert err.params["limit"] == 5
    assert row_counts(s.conn)["transition_def"] == 5


def test_required_field_limit(s, monkeypatch):
    v, ids = linear(s, 1)
    _, fields = make_work_type(s, "סוג", ("fa", "fb", "fc"))
    monkeypatch.setitem(wd.LIMITS, "required_fields", 2)
    wd.add_required_field(s, ids[0], fields["fa"])
    wd.add_required_field(s, ids[0], fields["fb"])
    refuses("wf_limit_reached", wd.add_required_field, s, ids[0], fields["fc"])
    refuses("wf_limit_reached", wd.set_required_fields, s, ids[0], list(fields.values()))
    assert {f.field_key for f in wd.describe_version(s.conn, v).stages[0].required_fields} == {"fa", "fb"}


def test_property_stage_order_matches_a_list_model(s):
    rng = random.Random(7)
    v = wd.ensure_draft(s, wd.create_definition(s, "אקראי"))
    model: list[int] = []
    for step in range(120):
        op = rng.choice(("add", "add", "insert", "move", "remove")) if model else "add"
        if op == "add":
            model.append(wd.add_stage(s, v, f"ש{step}"))
        elif op == "insert":
            index = rng.randint(1, len(model) + 1)
            model.insert(index - 1, wd.add_stage(s, v, f"ש{step}", position=index))
        elif op == "move":
            target = rng.choice(model)
            index = rng.randint(1, len(model))
            model.remove(target)
            model.insert(index - 1, target)
            wd.move_stage(s, target, index)
        else:
            victim = rng.choice(model)
            model.remove(victim)
            wd.remove_stage(s, victim)
        described = wd.describe_version(s.conn, v).stages
        assert [x.id for x in described] == model, (step, op)
        assert [x.position for x in described] == list(range(1, len(model) + 1))


# ================================================================================================== transitions


def test_all_transition_kinds_can_be_added_and_rework_loops_are_valid(s):
    v, (a, b, c) = linear(s)
    kinds = {"skip": (a, c), "branch": (a, c), "rework": (c, a), "reopen": (c, b)}
    for kind, (src, dst) in kinds.items():
        wd.add_transition(s, src, dst, kind, label=f"תווית {kind}", requires_reason=kind in ("rework", "reopen"))
    wd.add_transition(s, b, b, "rework")  # repeating a stage is a rework loop too
    d = wd.describe_version(s.conn, v)
    assert {tr.kind for tr in d.transitions} == {"advance", "skip", "branch", "rework", "reopen"}
    assert [tr.label for tr in d.transitions_from("stage_3")] == ["תווית rework", "תווית reopen"]
    # skip a->c skips stage 2 which is not optional: only that is wrong here, the loops are fine
    assert {p.code for p in wd.validate_draft(s.conn, v)} == {"skip_over_required"}
    wd.update_stage(s, b, is_optional=True)
    assert wd.validate_draft(s.conn, v) == []


def test_transition_validation_and_refusals(s):
    v, (a, b, c) = linear(s)
    for bad in ("teleport", "", None, 3):
        refuses("invalid_value", wd.add_transition, s, a, c, bad)
    refuses("wf_duplicate_transition", wd.add_transition, s, a, b, "advance")
    for kind in ("advance", "skip", "branch", "reopen"):
        refuses("wf_self_transition", wd.add_transition, s, a, a, kind)
    wd.add_transition(s, a, a, "rework")
    refuses("too_long", wd.add_transition, s, a, c, "branch", label="x" * 201)
    refuses("invalid_value", wd.add_transition, s, a, c, "branch", label="a\nb")
    refuses("invalid_value", wd.add_transition, s, a, c, "branch", requires_reason="yes")
    refuses("entity_not_found", wd.add_transition, s, a, 9999)
    refuses("entity_not_found", wd.add_transition, s, 9999, a)
    assert row_counts(s.conn)["transition_def"] == 3


def test_transitions_may_not_cross_versions(s):
    built = make_linear(s, "מעבר", publish=True)
    v2 = wd.ensure_draft(s, built.definition_id)
    draft_stage = stage_by_key(s.conn, v2, "stage_1")
    published_stage = built.stages["stage_3"]
    refuses("wf_cross_version", wd.add_transition, s, draft_stage, published_stage, "branch")
    other_v, (other,) = linear(s, 1, "אחר")
    refuses("wf_cross_version", wd.add_transition, s, draft_stage, other, "branch")
    refuses("wf_version_not_draft", wd.add_transition, s, published_stage, draft_stage, "branch")


def test_update_move_remove_transition(s):
    v, (a, b, c) = linear(s)
    t1 = wd.add_transition(s, a, c, "skip")
    t2 = wd.add_transition(s, a, c, "branch")
    refuses("wf_duplicate_transition", wd.update_transition, s, t2, kind="skip")
    refuses("wf_self_transition", wd.update_transition, s, wd.add_transition(s, b, b, "rework"), kind="advance")
    assert wd.update_transition(s, t1, label="חדש") == {"label": (None, "חדש")}
    assert wd.update_transition(s, t2, label="תווית", requires_reason=True) == {"label": (None, "תווית"), "requires_reason": (0, 1)}
    with pytest.raises(ValueError):
        wd.update_transition(s, t2, to_stage_id=a)
    ordering = [tr.id for tr in wd.describe_version(s.conn, v).transitions_from("stage_1")]
    wd.move_transition(s, ordering[-1], 1)
    assert [tr.position for tr in wd.describe_version(s.conn, v).transitions_from("stage_1")] == [1, 2, 3]
    assert wd.describe_version(s.conn, v).transitions_from("stage_1")[0].id == ordering[-1]
    refuses("invalid_value", wd.move_transition, s, t1, 9)
    wd.remove_transition(s, t1)
    assert [tr.position for tr in wd.describe_version(s.conn, v).transitions_from("stage_1")] == [1, 2]
    refuses("entity_not_found", wd.remove_transition, s, t1)
    assert audit_ops(s.conn, "transition_def")[-1] == "workflow_transition_removed"


def test_add_transition_with_position(s):
    v, (a, b, c) = linear(s)
    last = wd.add_transition(s, a, c, "skip", position=1)
    assert wd.describe_version(s.conn, v).transitions_from("stage_1")[0].id == last
    refuses("invalid_value", wd.add_transition, s, a, c, "branch", position=9)


# ================================================================================================== gates, deliverables, steps


def test_gate_crud_and_validation(s):
    v, (a, b, c) = linear(s)
    g = wd.add_gate(s, a, "  אישור  ", kind="checklist", applies_on="entry", description="תיאור", allow_override=True, approver_label="מנהל")
    gate = wd.describe_version(s.conn, v).stages[0].gates[0]
    assert (gate.name, gate.kind, gate.applies_on, gate.allow_override, gate.approver_label, gate.position) == ("אישור", "checklist", "entry", True, "מנהל", 1)
    for kind in ("approval", "checklist", "deliverable"):
        wd.add_gate(s, b, f"שער {kind}", kind=kind)
    for field, value, code in [
        ("kind", "signature", "invalid_value"), ("applies_on", "middle", "invalid_value"),
        ("allow_override", "no", "invalid_value"), ("approver_label", "x" * 201, "too_long"),
        ("description", "x" * 5001, "too_long"), ("name", " ", "required"),
    ]:
        refuses(code, wd.update_gate, s, g, **{field: value})
        if field != "name":
            refuses(code, wd.add_gate, s, a, "חדש", **{field: value})
    assert wd.update_gate(s, g, name="חדש", allow_override=False) == {"name": ("אישור", "חדש"), "allow_override": (1, 0)}
    with pytest.raises(ValueError):
        wd.update_gate(s, g, stage_id=b)
    g2 = wd.add_gate(s, a, "שני", position=1)
    assert [x.name for x in wd.describe_version(s.conn, v).stages[0].gates] == ["שני", "חדש"]
    wd.move_gate(s, g2, 2)
    assert [x.name for x in wd.describe_version(s.conn, v).stages[0].gates] == ["חדש", "שני"]
    refuses("invalid_value", wd.move_gate, s, g2, 3)
    wd.remove_gate(s, g)
    assert [(x.name, x.position) for x in wd.describe_version(s.conn, v).stages[0].gates] == [("שני", 1)]
    refuses("entity_not_found", wd.remove_gate, s, g)
    refuses("entity_not_found", wd.add_gate, s, 9999, "x")
    assert c


def test_deliverable_crud_and_validation(s):
    v, (a, b, c) = linear(s)
    d1 = wd.add_deliverable(s, a, "תוצר א", description="תיאור")
    d2 = wd.add_deliverable(s, a, "תוצר ב", required=False, position=1)
    assert [(x.name, x.required) for x in wd.describe_version(s.conn, v).stages[0].deliverables] == [("תוצר ב", False), ("תוצר א", True)]
    refuses("invalid_value", wd.add_deliverable, s, a, "x", required="yes")
    refuses("required", wd.add_deliverable, s, a, "")
    refuses("too_long", wd.add_deliverable, s, a, "x" * 201)
    assert wd.update_deliverable(s, d1, required=False, name="חדש") == {"required": (1, 0), "name": ("תוצר א", "חדש")}
    wd.move_deliverable(s, d2, 2)
    assert wd.describe_version(s.conn, v).stages[0].deliverables[1].id == d2
    wd.remove_deliverable(s, d1)
    assert [x.position for x in wd.describe_version(s.conn, v).stages[0].deliverables] == [1]
    refuses("entity_not_found", wd.update_deliverable, s, d1, name="x")
    assert b and c


@pytest.mark.parametrize("weight", [None, 0.5, 1, 3, 1e6])
def test_step_template_valid_weights(s, weight):
    v, (a, *_rest) = linear(s)
    wd.add_step_template(s, a, "צעד", weight=weight)
    assert wd.describe_version(s.conn, v).stages[0].step_templates[0].weight == (None if weight is None else float(weight))


@pytest.mark.parametrize("weight", [0, -1, -0.1, float("nan"), float("inf"), True, "1", [1]])
def test_step_template_invalid_weights(s, weight):
    v, (a, *_rest) = linear(s)
    step = wd.add_step_template(s, a, "צעד קיים")
    refuses("invalid_value", wd.add_step_template, s, a, "חדש", weight=weight)
    refuses("invalid_value", wd.update_step_template, s, step, weight=weight)
    assert [x.name for x in wd.describe_version(s.conn, v).stages[0].step_templates] == ["צעד קיים"]


def test_step_template_crud(s):
    v, (a, *_rest) = linear(s)
    s1 = wd.add_step_template(s, a, "ראשון", description="פירוט", weight=2)
    s2 = wd.add_step_template(s, a, "שני")
    s3 = wd.add_step_template(s, a, "שלישי", position=2)
    assert [x.name for x in wd.describe_version(s.conn, v).stages[0].step_templates] == ["ראשון", "שלישי", "שני"]
    wd.move_step_template(s, s2, 1)
    assert [x.position for x in wd.describe_version(s.conn, v).stages[0].step_templates] == [1, 2, 3]
    assert wd.update_step_template(s, s1, weight=None, description=None) == {"weight": (2.0, None), "description": ("פירוט", None)}
    wd.remove_step_template(s, s3)
    assert [x.name for x in wd.describe_version(s.conn, v).stages[0].step_templates] == ["שני", "ראשון"]
    refuses("invalid_value", wd.move_step_template, s, s1, 5)
    refuses("entity_not_found", wd.remove_step_template, s, s3)


def test_children_must_belong_to_an_editable_stage(s):
    built = build_experiments(s, publish=True)
    stage = built.stages["goal"]
    for fn, args in [
        (wd.add_gate, (stage, "x")), (wd.add_deliverable, (stage, "x")), (wd.add_step_template, (stage, "x")),
    ]:
        refuses("wf_version_not_draft", fn, s, *args)


# ================================================================================================== required fields


def test_required_fields(s):
    v, (a, b, _c) = linear(s)
    wt, fields = make_work_type(s, "סוג", ("goal", "method", "result"))
    wd.add_required_field(s, a, fields["goal"])
    wd.add_required_field(s, a, fields["method"])
    info = wd.describe_version(s.conn, v).stages[0].required_fields
    assert [(f.field_key, f.work_type_id, f.work_type_name, f.data_type, f.archived) for f in info] == [
        ("goal", wt, "סוג", "text", False), ("method", wt, "סוג", "text", False)
    ]
    refuses("wf_duplicate_required_field", wd.add_required_field, s, a, fields["goal"])
    refuses("entity_not_found", wd.add_required_field, s, a, 9999)
    refuses("entity_not_found", wd.add_required_field, s, 9999, fields["goal"])
    wd.remove_required_field(s, a, fields["goal"])
    refuses("entity_not_found", wd.remove_required_field, s, a, fields["goal"])
    assert [f.field_key for f in wd.describe_version(s.conn, v).stages[0].required_fields] == ["method"]
    assert audit_ops(s.conn, "stage_def")[-3:] == [
        "workflow_required_field_added", "workflow_required_field_added", "workflow_required_field_removed"
    ]
    wd.add_required_field(s, b, fields["method"])  # the same field may be required by several stages


def test_archived_fields_cannot_be_required(s):
    v, (a, *_rest) = linear(s)
    _wt, fields = make_work_type(s, "סוג", ("old",))
    store.update(s, "field_definition", fields["old"], {"archived_at": store.now()}, kind="field_definition")
    refuses("archived_ref", wd.add_required_field, s, a, fields["old"])
    refuses("archived_ref", wd.set_required_fields, s, a, [fields["old"]])
    assert wd.describe_version(s.conn, v).stages[0].required_fields == ()


def test_set_required_fields_replaces_atomically(s):
    v, (a, *_rest) = linear(s)
    _wt, fields = make_work_type(s, "סוג", ("fa", "fb", "fc"))
    wd.set_required_fields(s, a, [fields["fa"], fields["fb"], fields["fa"]])  # duplicates ignored
    assert [f.field_key for f in wd.describe_version(s.conn, v).stages[0].required_fields] == ["fa", "fb"]
    wd.set_required_fields(s, a, [fields["fc"], fields["fa"]])
    assert [f.field_key for f in wd.describe_version(s.conn, v).stages[0].required_fields] == ["fa", "fc"]
    before = row_counts(s.conn)
    refuses("entity_not_found", wd.set_required_fields, s, a, [fields["fb"], 9999])
    assert row_counts(s.conn) == before
    wd.set_required_fields(s, a, [])
    assert wd.describe_version(s.conn, v).stages[0].required_fields == ()


def test_set_required_fields_rolls_back_when_it_fails_midway(s, monkeypatch):
    v, (a, *_rest) = linear(s)
    _wt, fields = make_work_type(s, "סוג", ("fa", "fb", "fc"))
    wd.set_required_fields(s, a, [fields["fa"]])
    real = wd.add_required_field
    calls = {"n": 0}

    def flaky(session, stage_id, field_id):
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("disk full")
        return real(session, stage_id, field_id)

    monkeypatch.setattr(wd, "add_required_field", flaky)
    before = row_counts(s.conn)
    with pytest.raises(RuntimeError):
        wd.set_required_fields(s, a, [fields["fb"], fields["fc"]])
    assert row_counts(s.conn) == before
    assert [f.field_key for f in wd.describe_version(s.conn, v).stages[0].required_fields] == ["fa"]


# ================================================================================================== immutability

DEFINITION_LEVEL = {
    "create_definition", "update_definition", "rename_definition", "archive_definition", "restore_definition",
    "ensure_draft", "discard_draft", "publish_draft", "duplicate_definition",
}


def published_and_retired(s):
    """Experiments definition with v1 retired and v2 published (plus the fields used by v1)."""
    built = build_experiments(s, publish=True)
    wd.ensure_draft(s, built.definition_id)
    v2 = wd.publish_draft(s, built.definition_id)
    return built, built.version_id, v2


def edit_calls(s, version_id: int, free_field_id: int) -> dict:
    """One zero-argument call per version-level edit function, all aimed at ``version_id``."""
    d = wd.describe_version(s.conn, version_id)
    a, c = d.stages[0], d.stages[2]
    with_gate = next(x for x in d.stages if x.gates)
    with_deliverable = next(x for x in d.stages if x.deliverables)
    with_step = next(x for x in d.stages if x.step_templates)
    with_field = next(x for x in d.stages if x.required_fields)
    tr = d.transitions[0]
    return {
        "add_stage": lambda: wd.add_stage(s, version_id, "חדש"),
        "update_stage": lambda: wd.update_stage(s, a.id, name="x"),
        "move_stage": lambda: wd.move_stage(s, a.id, 2),
        "remove_stage": lambda: wd.remove_stage(s, a.id),
        "add_transition": lambda: wd.add_transition(s, a.id, c.id, "branch"),
        "update_transition": lambda: wd.update_transition(s, tr.id, label="x"),
        "move_transition": lambda: wd.move_transition(s, tr.id, 1),
        "remove_transition": lambda: wd.remove_transition(s, tr.id),
        "add_gate": lambda: wd.add_gate(s, a.id, "חדש"),
        "update_gate": lambda: wd.update_gate(s, with_gate.gates[0].id, name="x"),
        "move_gate": lambda: wd.move_gate(s, with_gate.gates[0].id, 1),
        "remove_gate": lambda: wd.remove_gate(s, with_gate.gates[0].id),
        "add_deliverable": lambda: wd.add_deliverable(s, a.id, "חדש"),
        "update_deliverable": lambda: wd.update_deliverable(s, with_deliverable.deliverables[0].id, name="x"),
        "move_deliverable": lambda: wd.move_deliverable(s, with_deliverable.deliverables[0].id, 1),
        "remove_deliverable": lambda: wd.remove_deliverable(s, with_deliverable.deliverables[0].id),
        "add_step_template": lambda: wd.add_step_template(s, a.id, "חדש"),
        "update_step_template": lambda: wd.update_step_template(s, with_step.step_templates[0].id, name="x"),
        "move_step_template": lambda: wd.move_step_template(s, with_step.step_templates[0].id, 1),
        "remove_step_template": lambda: wd.remove_step_template(s, with_step.step_templates[0].id),
        "add_required_field": lambda: wd.add_required_field(s, a.id, free_field_id),
        "remove_required_field": lambda: wd.remove_required_field(s, with_field.id, with_field.required_fields[0].field_id),
        "set_required_fields": lambda: wd.set_required_fields(s, a.id, []),
        "set_draft_notes": lambda: wd.set_draft_notes(s, version_id, "x"),
    }


@pytest.mark.parametrize("which", ["published", "retired"])
def test_every_edit_of_a_non_draft_version_is_refused_with_a_clean_error(s, which):
    built, v1, v2 = published_and_retired(s)
    version = v2 if which == "published" else v1
    assert wd.get_version(s.conn, version).status == which
    calls = edit_calls(s, version, built.fields["protocol_version"])
    assert set(calls) == set(wd.MUTATORS) - DEFINITION_LEVEL  # a new mutator must be added to this table
    before_counts, before_content = row_counts(s.conn), content(s.conn, version)
    for name, call in calls.items():
        err = refuses("wf_version_not_draft", call)  # a ValidationError, never a raw sqlite3.IntegrityError
        assert err.params["status"] == which, name
        assert err.user_message() == t("error.wf_version_not_draft")
    assert row_counts(s.conn) == before_counts  # nothing written, not even audit rows
    assert content(s.conn, version) == before_content


RAW_STATEMENTS = {
    "stage insert": "INSERT INTO stage_def (uid, version_id, stage_key, name) VALUES ('raw1', :v, 'rawkey', 'x')",
    "stage update": "UPDATE stage_def SET name = 'x' WHERE version_id = :v",
    "stage delete": "DELETE FROM stage_def WHERE version_id = :v",
    "transition insert": "INSERT INTO transition_def (uid, version_id, from_stage_id, to_stage_id, kind) "
    "SELECT 'raw2', :v, a.id, b.id, 'branch' FROM stage_def a, stage_def b "
    "WHERE a.version_id = :v AND b.version_id = :v AND a.stage_key = 'goal' AND b.stage_key = 'summarize'",
    "transition update": "UPDATE transition_def SET label = 'x' WHERE version_id = :v",
    "transition delete": "DELETE FROM transition_def WHERE version_id = :v",
    "gate insert": "INSERT INTO gate_def (uid, version_id, stage_id, kind, name) "
    "SELECT 'raw3', :v, id, 'approval', 'x' FROM stage_def WHERE version_id = :v LIMIT 1",
    "gate update": "UPDATE gate_def SET name = 'x' WHERE version_id = :v",
    "gate delete": "DELETE FROM gate_def WHERE version_id = :v",
    "gate moved out": "UPDATE gate_def SET version_id = :d WHERE version_id = :v",
    "gate moved in": "UPDATE gate_def SET version_id = :v WHERE version_id = :d",
    "deliverable insert": "INSERT INTO deliverable_def (uid, version_id, stage_id, name) "
    "SELECT 'raw4', :v, id, 'x' FROM stage_def WHERE version_id = :v LIMIT 1",
    "deliverable update": "UPDATE deliverable_def SET name = 'x' WHERE version_id = :v",
    "deliverable delete": "DELETE FROM deliverable_def WHERE version_id = :v",
    "step insert": "INSERT INTO step_template (uid, version_id, stage_id, name) "
    "SELECT 'raw5', :v, id, 'x' FROM stage_def WHERE version_id = :v LIMIT 1",
    "step update": "UPDATE step_template SET name = 'x' WHERE version_id = :v",
    "step delete": "DELETE FROM step_template WHERE version_id = :v",
    "required field insert": "INSERT INTO stage_required_field (stage_id, field_id) SELECT s.id, "
    "(SELECT MIN(id) FROM field_definition) FROM stage_def s WHERE s.version_id = :v AND s.stage_key = 'design'",
    "required field update": "UPDATE stage_required_field SET field_id = field_id "
    "WHERE stage_id IN (SELECT id FROM stage_def WHERE version_id = :v)",
    "required field delete": "DELETE FROM stage_required_field "
    "WHERE stage_id IN (SELECT id FROM stage_def WHERE version_id = :v)",
    "version renumbered": "UPDATE workflow_version SET version_no = 99 WHERE id = :v",
    "version notes": "UPDATE workflow_version SET notes = 'x' WHERE id = :v AND status = 'retired'",
    "version deleted": "DELETE FROM workflow_version WHERE id = :v",
}


RAW_CASES = [
    (which, name)
    for which in ("published", "retired")
    for name in sorted(RAW_STATEMENTS)
    if (which, name) != ("published", "version notes")  # that statement only targets retired versions
]


@pytest.mark.parametrize(("which", "name"), RAW_CASES)
def test_raw_sql_cannot_change_published_or_retired_versions(s, which, name):
    built, v1, v2 = published_and_retired(s)
    draft = wd.ensure_draft(s, built.definition_id)  # v3, the "other side" of the move statements
    version = v2 if which == "published" else v1
    snapshot = row_counts(s.conn)
    before = {v: content(s.conn, v) for v in (v1, v2, draft)}
    with pytest.raises(sqlite3.IntegrityError, match="version_immutable"):
        s.conn.execute(RAW_STATEMENTS[name], {"v": version, "d": draft})
    assert row_counts(s.conn) == snapshot
    assert {v: content(s.conn, v) for v in (v1, v2, draft)} == before
    assert not s.conn.in_transaction


def test_raw_sql_version_status_machine(s):
    built, v1, v2 = published_and_retired(s)
    draft = wd.ensure_draft(s, built.definition_id)
    for sql, params, marker in [
        ("UPDATE workflow_version SET status = 'draft' WHERE id = ?", (v2,), "version_bad_transition"),
        ("UPDATE workflow_version SET status = 'retired' WHERE id = ?", (draft,), "version_bad_transition"),
        ("UPDATE workflow_version SET status = 'published' WHERE id = ?", (v1,), "version_immutable"),
        ("UPDATE workflow_version SET published_at = NULL WHERE id = ?", (v2,), "version_immutable"),
        ("UPDATE workflow_version SET based_on_version_id = NULL WHERE id = ?", (v2,), "version_immutable"),
    ]:
        with pytest.raises(sqlite3.IntegrityError, match=marker):
            s.conn.execute(sql, params)
    # the one-draft rule and the same-version rule of transitions live in the database too
    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
        s.conn.execute(
            "INSERT INTO workflow_version (uid, definition_id, version_no, status, created_at) "
            "VALUES ('x', ?, 9, 'draft', 'now')", (built.definition_id,))
    other = make_linear(s, "אחר")
    with pytest.raises(sqlite3.IntegrityError, match="transition_version_mismatch"):
        s.conn.execute(
            "INSERT INTO transition_def (uid, version_id, from_stage_id, to_stage_id, kind) VALUES ('x', ?, ?, ?, 'branch')",
            (draft, stage_by_key(s.conn, draft, "goal"), next(iter(other.stages.values()))),
        )
    assert [v.status for v in wd.list_versions(s.conn, built.definition_id)] == ["retired", "published", "draft"]


def test_instances_stay_pinned_to_the_version_they_started_on(s):
    built = build_experiments(s, publish=True)
    stamp = store.now()
    project = store.insert(s, "project", store.add_norm({"name": "פרויקט ניסוי"}), kind="project")
    s.conn.execute(
        "INSERT INTO workflow_instance (uid, project_id, version_id, started_at, created_at, updated_at) VALUES ('i1', ?, ?, ?, ?, ?)",
        (project, built.version_id, stamp, stamp, stamp),
    )
    before = content(s.conn, built.version_id)
    v2 = wd.ensure_draft(s, built.definition_id)
    wd.update_stage(s, stage_by_key(s.conn, v2, "goal"), name="שם חדש לשלב")
    wd.update_stage(s, stage_by_key(s.conn, v2, "design"), duration_days=9)
    wd.publish_draft(s, built.definition_id)
    pinned = s.conn.execute("SELECT version_id FROM workflow_instance WHERE uid = 'i1'").fetchone()[0]
    assert pinned == built.version_id and wd.get_version(s.conn, pinned).status == "retired"
    assert content(s.conn, built.version_id) == before  # the instance still sees exactly what it started with
    assert wd.get_definition(s.conn, built.definition_id).instance_count == 1
    other = store.insert(s, "project", store.add_norm({"name": "פרויקט שני"}), kind="project")
    insert = "INSERT INTO workflow_instance (uid, project_id, version_id, started_at, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)"
    with pytest.raises(sqlite3.IntegrityError, match="version_not_published"):
        s.conn.execute(insert, ("i2", other, built.version_id, stamp, stamp, stamp))
    s.conn.execute(insert, ("i2", other, v2, stamp, stamp, stamp))
    with pytest.raises(sqlite3.IntegrityError, match="migration_required"):
        s.conn.execute("UPDATE workflow_instance SET version_id = ? WHERE uid = 'i1'", (v2,))


# ================================================================================================== validate_draft


def chain(s, n: int = 3):
    return linear(s, n)


def sc_no_stages(s):
    return wd.ensure_draft(s, wd.create_definition(s, "ריק"))


def sc_no_initial(s):
    v, ids = chain(s)
    wd.update_stage(s, ids[0], is_initial=False)
    return v


def sc_multiple_initial(s):
    v, _ = chain(s)
    s.conn.execute("DROP INDEX ux_stage_def_initial")  # the index normally makes this state impossible
    s.conn.execute("UPDATE stage_def SET is_initial = 1 WHERE version_id = ?", (v,))
    return v


def sc_initial_optional(s):
    v, ids = chain(s)
    wd.update_stage(s, ids[0], is_optional=True)
    return v


def sc_bad_key(s):
    v, ids = chain(s)
    # The schema now refuses a malformed key; the validator is the second line of defence for files written by
    # another tool, so the corrupt row is planted with CHECK constraints off.
    s.conn.execute("PRAGMA ignore_check_constraints=ON")
    try:
        s.conn.execute("UPDATE stage_def SET stage_key = 'ab c' WHERE id = ?", (ids[1],))
    finally:
        s.conn.execute("PRAGMA ignore_check_constraints=OFF")
    return v


def sc_duplicate_name(s):
    v, ids = chain(s)
    wd.update_stage(s, ids[1], name=" שלב 1 ")
    return v


def sc_empty_name(s):
    v, ids = chain(s)
    s.conn.execute("PRAGMA ignore_check_constraints=ON")  # the schema now refuses a whitespace-only name
    try:
        s.conn.execute("UPDATE stage_def SET name = char(9) WHERE id = ?", (ids[1],))
    finally:
        s.conn.execute("PRAGMA ignore_check_constraints=OFF")
    return v


def sc_unreachable(s):
    v, ids = chain(s)
    orphan = wd.add_stage(s, v, "יתום", position=2)  # leads on to the last stage, but nothing leads to it
    wd.add_transition(s, orphan, ids[2])
    return v


def sc_dead_end(s):
    v, ids = chain(s)
    wd.remove_transition(s, wd.describe_version(s.conn, v).transitions[1].id)
    return v


def sc_terminal_forward(s):
    v, ids = chain(s)
    wd.update_stage(s, ids[1], is_terminal=True)
    return v


def sc_not_forward(s):
    v, ids = chain(s)
    wd.add_transition(s, ids[1], ids[0], "advance")
    return v


def sc_skip_nothing(s):
    v, ids = chain(s)
    wd.add_transition(s, ids[0], ids[1], "skip")
    return v


def sc_skip_required(s):
    v, ids = chain(s)
    wd.add_transition(s, ids[0], ids[2], "skip")
    return v


def sc_rework_forward(s):
    v, ids = chain(s)
    wd.add_transition(s, ids[0], ids[2], "rework")
    return v


def sc_reopen_non_terminal(s):
    v, ids = chain(s)
    wd.add_transition(s, ids[1], ids[0], "reopen")
    return v


def sc_element_other_version(s):
    v, ids = chain(s)
    other_v, (other_stage,) = linear(s, 1, "אחר")
    # The schema refuses a gate whose stage belongs to another version (child_version_mismatch); the validator is the
    # second line of defence for a file written by another tool, so the trigger is dropped to plant the bad row.
    s.conn.execute("DROP TRIGGER gate_def_version_locked_ins")
    s.conn.execute(
        "INSERT INTO gate_def (uid, version_id, stage_id, kind, name) VALUES ('gx', ?, ?, 'approval', 'שער תועה')",
        (v, other_stage),
    )
    return v


def sc_deliverable_gate_empty(s):
    v, ids = chain(s)
    wd.add_gate(s, ids[1], "בדיקת תוצר", kind="deliverable")
    return v


def sc_required_field_archived(s):
    v, ids = chain(s)
    _wt, fields = make_work_type(s, "סוג", ("fone",))
    wd.add_required_field(s, ids[1], fields["fone"])
    s.conn.execute("UPDATE field_definition SET archived_at = '2026-01-01T00:00:00Z' WHERE id = ?", (fields["fone"],))
    return v


# code -> (scenario, exact set of codes expected, stage keys expected on that code or None)
SCENARIOS = {
    "no_stages": (sc_no_stages, {"no_stages"}, None),
    "no_initial_stage": (sc_no_initial, {"no_initial_stage"}, None),
    "multiple_initial_stages": (sc_multiple_initial, {"multiple_initial_stages"}, None),
    "initial_stage_optional": (sc_initial_optional, {"initial_stage_optional"}, {"stage_1"}),
    "bad_stage_key": (sc_bad_key, {"bad_stage_key"}, {"ab c"}),
    "duplicate_stage_name": (sc_duplicate_name, {"duplicate_stage_name"}, {"stage_2"}),
    "empty_name": (sc_empty_name, {"empty_name"}, {"stage_2"}),
    "unreachable_stage": (sc_unreachable, {"unreachable_stage"}, {"stage_4"}),
    "dead_end_stage": (sc_dead_end, {"dead_end_stage", "unreachable_stage"}, {"stage_2"}),
    "terminal_has_forward": (sc_terminal_forward, {"terminal_has_forward"}, {"stage_2"}),
    "transition_not_forward": (sc_not_forward, {"transition_not_forward"}, {"stage_2"}),
    "skip_skips_nothing": (sc_skip_nothing, {"skip_skips_nothing"}, {"stage_1"}),
    "skip_over_required": (sc_skip_required, {"skip_over_required"}, {"stage_1"}),
    "rework_target_not_earlier": (sc_rework_forward, {"rework_target_not_earlier"}, {"stage_1"}),
    "reopen_from_non_terminal": (sc_reopen_non_terminal, {"reopen_from_non_terminal"}, {"stage_2"}),
    "element_stage_missing": (sc_element_other_version, {"element_stage_missing"}, None),
    "deliverable_gate_empty": (sc_deliverable_gate_empty, {"deliverable_gate_empty"}, {"stage_2"}),
    "required_field_archived": (sc_required_field_archived, {"required_field_archived"}, {"stage_2"}),
}


def test_every_problem_code_has_a_scenario():
    assert set(SCENARIOS) == set(wd.PROBLEM_CODES)


def _message_params(problem) -> dict:
    values = dict(problem.params)
    if "kind" in values:
        values["kind"] = t(f"wfdef.kind.{values['kind']}")
    if "what" in values:
        values["what"] = t(f"wfdef.element.{values['what']}")
    for key, default in (("stage", problem.stage_key or ""), ("other", ""), ("kind", ""), ("what", "")):
        values.setdefault(key, default)
    return values


@pytest.mark.parametrize("code", sorted(SCENARIOS))
def test_validate_draft_reports_each_problem_code(s, code):
    scenario, exact, stage_keys = SCENARIOS[code]
    version = scenario(s)
    problems = wd.validate_draft(s.conn, version)
    assert {p.code for p in problems} == exact, [(p.code, p.stage_key, p.detail) for p in problems]
    hits = [p for p in problems if p.code == code]
    assert hits
    if stage_keys is not None:
        assert {p.stage_key for p in hits} == stage_keys
    for p in problems:  # every problem has an English technical detail and a Hebrew, fully formatted message
        assert p.detail and not re.search(r"[֐-׿]", p.detail)
        message = p.message()
        assert re.search(r"[֐-׿]", message) and "{" not in message and "}" not in message
        assert message == t(f"wfdef.problem.{p.code}", **_message_params(p))


def test_blank_names_of_gates_deliverables_and_steps_are_reported(s):
    v, ids = chain(s)
    wd.add_gate(s, ids[0], "שער")
    wd.add_deliverable(s, ids[1], "תוצר")
    wd.add_step_template(s, ids[2], "צעד")
    s.conn.execute("PRAGMA ignore_check_constraints=ON")  # the schema now refuses whitespace-only names
    try:
        for table in ("gate_def", "deliverable_def", "step_template"):
            s.conn.execute("UPDATE " + table + " SET name = char(10) WHERE version_id = ?", (v,))  # static names
    finally:
        s.conn.execute("PRAGMA ignore_check_constraints=OFF")
    problems = wd.validate_draft(s.conn, v)
    assert [(p.code, p.stage_key, dict(p.params)["what"]) for p in problems] == [
        ("empty_name", "stage_1", "gate"), ("empty_name", "stage_2", "deliverable"), ("empty_name", "stage_3", "step_template"),
    ]


def test_valid_shapes_have_no_problems(s):
    assert wd.validate_draft(s.conn, chain(s)[0]) == []
    single = wd.ensure_draft(s, wd.create_definition(s, "יחיד"))
    wd.add_stage(s, single, "הכול בשלב אחד", is_terminal=True)
    assert wd.validate_draft(s.conn, single) == []
    for built in (build_experiments(s), build_lifecycle(s)):
        assert wd.validate_draft(s.conn, built.version_id) == []


def test_all_problems_are_reported_together_and_deterministically(s):
    v, ids = chain(s, 4)
    wd.update_stage(s, ids[0], is_optional=True)
    wd.add_transition(s, ids[0], ids[3], "skip")  # skips required stages
    wd.add_transition(s, ids[1], ids[0], "branch")  # backwards
    wd.update_stage(s, ids[3], is_terminal=False)  # now a dead end
    first = [(p.code, p.stage_key) for p in wd.validate_draft(s.conn, v)]
    assert first == [(p.code, p.stage_key) for p in wd.validate_draft(s.conn, v)]
    assert {c for c, _ in first} == {"initial_stage_optional", "dead_end_stage", "skip_over_required", "transition_not_forward"}


def test_rework_loops_are_valid_but_must_point_back(s):
    v, (a, b, c) = chain(s)
    wd.add_transition(s, c, a, "rework")
    wd.add_transition(s, b, b, "rework")
    wd.add_transition(s, c, b, "reopen")
    assert wd.validate_draft(s.conn, v) == []
    wd.add_transition(s, a, b, "rework")  # forward rework is the invalid one
    assert [p.code for p in wd.validate_draft(s.conn, v)] == ["rework_target_not_earlier"]


def test_skip_may_bypass_several_optional_stages_and_only_optional_ones(s):
    v, (a, b, c, d) = chain(s, 4)
    wd.update_stage(s, b, is_optional=True)
    wd.update_stage(s, c, is_optional=True)
    wd.add_transition(s, a, d, "skip")
    wd.add_transition(s, a, c, "skip")
    wd.add_transition(s, b, d, "skip")
    assert wd.validate_draft(s.conn, v) == []
    wd.update_stage(s, c, is_optional=False)
    assert {(p.code, p.stage_key) for p in wd.validate_draft(s.conn, v)} == {
        ("skip_over_required", "stage_1"), ("skip_over_required", "stage_2"),
    }


def test_branching_diamond_is_valid(s):
    did = wd.create_definition(s, "יהלום")
    v = wd.ensure_draft(s, did)
    setup, fast, full, report = (wd.add_stage(s, v, n) for n in ("הכנה", "הרצה מהירה", "הרצה מלאה", "דוח"))
    wd.update_stage(s, report, is_terminal=True)
    wd.add_transition(s, setup, fast, "advance")
    wd.add_transition(s, setup, full, "branch", label="נדרשת הרצה מלאה")
    wd.add_transition(s, fast, report, "advance")
    wd.add_transition(s, full, report, "advance")
    assert wd.validate_draft(s.conn, v) == []
    wd.publish_draft(s, did)


def test_validate_works_on_published_versions(s):
    built = build_lifecycle(s, publish=True)
    assert wd.validate_draft(s.conn, built.version_id) == []


# ================================================================================================== publish


def test_publish_refuses_an_invalid_draft_with_all_problems_and_changes_nothing(s):
    v, ids = chain(s)
    did = wd.get_version(s.conn, v).definition_id
    wd.update_stage(s, ids[0], is_optional=True)
    wd.add_transition(s, ids[0], ids[2], "skip")
    before = row_counts(s.conn)
    err = refuses("wf_draft_invalid", wd.publish_draft, s, did)
    assert isinstance(err, wd.DraftInvalidError)
    assert {p.code for p in err.problems} == {"initial_stage_optional", "skip_over_required"}
    message = err.user_message()
    assert t("error.wf_draft_invalid", count=2) in message and all(p.message() in message for p in err.problems)
    assert row_counts(s.conn) == before and wd.get_version(s.conn, v).status == "draft"
    wd.update_stage(s, ids[0], is_optional=False)
    wd.remove_transition(s, next(tr.id for tr in wd.describe_version(s.conn, v).transitions if tr.kind == "skip"))
    assert wd.publish_draft(s, did) == v


def test_publish_error_message_is_capped_but_counts_everything(s):
    v, ids = chain(s, 1)
    did = wd.get_version(s.conn, v).definition_id
    for i in range(10):
        wd.add_stage(s, v, f"מנותק {i}")  # each is unreachable and a dead end
    err = refuses("wf_draft_invalid", wd.publish_draft, s, did)
    assert len(err.problems) == 20  # ten orphans, each unreachable and a dead end
    assert t("wfdef.problem.more", count=len(err.problems) - 12) in err.user_message()
    assert err.user_message().count("•") == 12


def test_publish_of_a_definition_without_stages_or_without_a_draft(s):
    did = wd.create_definition(s, "ריק")
    err = refuses("wf_draft_invalid", wd.publish_draft, s, did)
    assert [p.code for p in err.problems] == ["no_stages"]
    wd.discard_draft(s, did)
    refuses("wf_no_draft", wd.publish_draft, s, did)


def test_publish_records_audit_and_timestamps(s):
    built = make_linear(s, "ביקורת", publish=True)
    assert audit_ops(s.conn, "workflow_version") == ["workflow_draft_created", "workflow_published"]
    v2 = wd.ensure_draft(s, built.definition_id)
    wd.publish_draft(s, built.definition_id)
    assert audit_ops(s.conn, "workflow_version")[-3:] == ["workflow_draft_created", "workflow_retired", "workflow_published"]
    assert wd.get_version(s.conn, v2).published_at >= wd.get_version(s.conn, built.version_id).published_at


def test_publish_is_atomic(s, monkeypatch):
    built = make_linear(s, "אטומי", publish=True)
    v2 = wd.ensure_draft(s, built.definition_id)
    real = store.update

    def failing_on_publish(session, table, row_id, changes, **kwargs):
        if kwargs.get("operation") == wd.OP_PUBLISHED:
            raise RuntimeError("disk full")
        return real(session, table, row_id, changes, **kwargs)

    monkeypatch.setattr(wd.store, "update", failing_on_publish)
    before = row_counts(s.conn)
    with pytest.raises(RuntimeError):
        wd.publish_draft(s, built.definition_id)  # the previous version was already retired when this failed
    assert row_counts(s.conn) == before and not s.conn.in_transaction
    assert [(v.id, v.status) for v in wd.list_versions(s.conn, built.definition_id)] == [(built.version_id, "published"), (v2, "draft")]


# ================================================================================================== read model


def test_describe_version_is_in_display_order(s):
    built = build_experiments(s)
    v = built.version_id
    d = wd.describe_version(s.conn, v)
    assert d.stage_keys() == tuple(built.stages)
    assert d.stage("goal") is d.stages[0] and d.stage("nope") is None
    assert d.stage_by_id(built.stages["verify"]).stage_key == "verify"
    assert [(tr.kind, tr.to_key) for tr in d.transitions_from("verify")] == [
        ("advance", "summarize"), ("rework", "execute"), ("rework", "analyze"), ("branch", "summarize"),
    ]
    assert {tr.kind for tr in d.transitions_to("verify")} == {"advance", "reopen"}
    wd.move_stage(s, built.stages["summarize"], 1)
    moved = wd.describe_version(s.conn, v)
    assert moved.stage_keys()[0] == "summarize" and [x.position for x in moved.stages] == list(range(1, 9))
    assert moved.transitions[0].from_key == "summarize"  # transitions follow the stage order, then their own position
    assert isinstance(moved.stages, tuple) and isinstance(moved.transitions, tuple)
    with pytest.raises(AttributeError):  # frozen dataclasses (dataclasses.FrozenInstanceError)
        moved.stages[0].name = "x"  # type: ignore[misc]


def test_list_versions_latest_published_and_draft_version(s):
    built = make_linear(s, "גרסאות")
    did = built.definition_id
    assert wd.latest_published(s.conn, did) is None and wd.draft_version(s.conn, did).id == built.version_id
    wd.publish_draft(s, did)
    assert wd.draft_version(s.conn, did) is None and wd.latest_published(s.conn, did).id == built.version_id
    assert [v.version_no for v in wd.list_versions(s.conn, did)] == [1]


# ================================================================================================== diff


def diff_base(s) -> SimpleNamespace:
    """Published v1 (three stages, one of everything on 'second') and an open draft v2 that is still identical."""
    did = wd.create_definition(s, "להשוואה")
    v1 = wd.ensure_draft(s, did)
    a = wd.add_stage(s, v1, "ראשון", stage_key="first")
    b = wd.add_stage(s, v1, "שני", stage_key="second")
    c = wd.add_stage(s, v1, "שלישי", stage_key="third", is_terminal=True)
    wd.add_transition(s, a, b)
    wd.add_transition(s, b, c)
    wd.add_gate(s, b, "שער א", kind="approval", approver_label="מאשר")
    wd.add_gate(s, b, "שער ב", kind="checklist")
    wd.add_deliverable(s, b, "תוצר א")
    wd.add_deliverable(s, b, "תוצר ב", required=False)
    wd.add_step_template(s, b, "צעד א")
    wd.add_step_template(s, b, "צעד ב", weight=2)
    _, fields = make_work_type(s, "סוג", ("fone", "ftwo", "fthree"))
    wd.add_required_field(s, b, fields["fone"])
    wd.publish_draft(s, did)
    return SimpleNamespace(did=did, v1=v1, v2=wd.ensure_draft(s, did), fields=fields, s=s)


def sid(ctx, key: str) -> int:
    return stage_by_key(ctx.s.conn, ctx.v2, key)


def child(ctx, key: str, collection: str, name: str):
    stage = wd.describe_version(ctx.s.conn, ctx.v2).stage(key)
    return next(x for x in getattr(stage, collection) if x.name == name)


def the_diff(ctx):
    return wd.diff_versions(ctx.s.conn, ctx.v1, ctx.v2)


def test_diff_of_identical_versions_is_empty(s):
    ctx = diff_base(s)
    d = the_diff(ctx)
    assert d.is_empty and d.stages == () and d.moved_stages == () and d.transitions == ()
    assert (d.added_stages, d.removed_stages, d.changed_stages, d.renamed_stages) == ((), (), (), ())
    assert wd.diff_versions(s.conn, ctx.v1, ctx.v1).is_empty


def test_diff_added_stage_lists_its_content_as_added(s):
    ctx = diff_base(s)
    new = wd.add_stage(s, ctx.v2, "רביעי", stage_key="fourth", position=2)
    wd.add_gate(s, new, "שער חדש")
    wd.add_deliverable(s, new, "תוצר חדש")
    wd.add_step_template(s, new, "צעד חדש")
    wd.add_required_field(s, new, ctx.fields["ftwo"])
    d = the_diff(ctx)
    assert [x.stage_key for x in d.added_stages] == ["fourth"] and d.removed_stages == () and d.changed_stages == ()
    added = d.stage("fourth")
    assert (added.status, added.old_name, added.new_name) == ("added", None, "רביעי")
    assert [(g.status, g.name) for g in added.gates] == [("added", "שער חדש")]
    assert [(x.status, x.name) for x in added.deliverables] == [("added", "תוצר חדש")]
    assert [(x.status, x.name) for x in added.step_templates] == [("added", "צעד חדש")]
    assert [(x.status, x.ref) for x in added.required_fields] == [("added", "ftwo")]
    assert d.moved_stages == ()  # inserting in the middle does not "move" the stages both versions share
    assert not d.is_empty


def test_diff_removed_stage_is_reported_as_retired_with_its_content(s):
    ctx = diff_base(s)
    wd.remove_stage(s, sid(ctx, "second"))
    d = the_diff(ctx)
    gone = d.stage("second")
    assert [x.stage_key for x in d.removed_stages] == ["second"] and d.added_stages == ()
    assert (gone.status, gone.old_name, gone.new_name) == ("removed", "שני", None)
    assert {g.name for g in gone.gates} == {"שער א", "שער ב"} and {g.status for g in gone.gates} == {"removed"}
    assert len(gone.deliverables) == 2 and len(gone.step_templates) == 2
    assert [(f.status, f.ref) for f in gone.required_fields] == [("removed", "fone")]
    assert {(x.status, x.ref) for x in d.transitions} == {("removed", "first>second:advance"), ("removed", "second>third:advance")}


def test_diff_renamed_stage(s):
    ctx = diff_base(s)
    wd.update_stage(s, sid(ctx, "second"), name="שני חדש")
    d = the_diff(ctx)
    assert [x.stage_key for x in d.renamed_stages] == ["second"] and d.added_stages == () and d.removed_stages == ()
    stage = d.stage("second")
    assert stage.changes == (wd.Change("name", "שני", "שני חדש"),) and stage.renamed
    assert (stage.old_name, stage.new_name, stage.changed_fields()) == ("שני", "שני חדש", ("name",))
    assert stage.gates == stage.deliverables == stage.step_templates == stage.required_fields == ()


@pytest.mark.parametrize(
    "field, new",
    [
        ("name", "שם אחר"), ("description", "תיאור"), ("is_optional", True), ("is_terminal", True),
        ("duration_days", 9), ("duration_basis", "workdays"), ("owner_label", "אחראי"), ("reviewer_label", "בודק"),
        ("entry_criteria", "כניסה"), ("exit_criteria", "יציאה"), ("require_steps_done", True), ("color", "#112233"),
    ],
)
def test_diff_reports_each_stage_attribute_change_exactly(s, field, new):
    ctx = diff_base(s)
    old = getattr(wd.describe_version(s.conn, ctx.v1).stage("second"), field)
    wd.update_stage(s, sid(ctx, "second"), **{field: new})
    d = the_diff(ctx)
    assert [x.stage_key for x in d.changed_stages] == ["second"]
    assert d.stage("second").changes == (wd.Change(field, old, new),)
    wd.update_stage(s, sid(ctx, "second"), **{field: old})  # changing it back leaves no difference
    assert the_diff(ctx).is_empty


def test_diff_initial_stage_switch_changes_two_stages(s):
    ctx = diff_base(s)
    wd.update_stage(s, sid(ctx, "second"), is_initial=True)
    d = the_diff(ctx)
    assert d.stage("first").changes == (wd.Change("is_initial", True, False),)
    assert d.stage("second").changes == (wd.Change("is_initial", False, True),)


def test_diff_moved_stages(s):
    ctx = diff_base(s)
    wd.move_stage(s, sid(ctx, "first"), 2)
    d = the_diff(ctx)
    assert {m.stage_key: (m.old_index, m.new_index) for m in d.moved_stages} == {"first": (1, 2), "second": (2, 1)}
    assert d.stages == () and not d.is_empty
    wd.move_stage(s, sid(ctx, "third"), 1)  # order is now third, second, first
    d = the_diff(ctx)
    assert {m.stage_key: (m.old_index, m.new_index) for m in d.moved_stages} == {
        "first": (1, 3), "third": (3, 1)  # "second" keeps index 2
    }


def test_diff_required_fields(s):
    ctx = diff_base(s)
    wd.add_required_field(s, sid(ctx, "second"), ctx.fields["ftwo"])
    wd.remove_required_field(s, sid(ctx, "second"), ctx.fields["fone"])
    stage = the_diff(ctx).stage("second")
    assert {(x.status, x.ref) for x in stage.required_fields} == {("added", "ftwo"), ("removed", "fone")}
    assert stage.changes == () and stage.gates == ()


def test_diff_gate_changes_keep_identity_across_renames(s):
    ctx = diff_base(s)
    gate_a, gate_b = wd.describe_version(s.conn, ctx.v1).stage("second").gates
    wd.update_gate(
        s, child(ctx, "second", "gates", "שער א").id, name="שער א מעודכן", kind="checklist", applies_on="entry",
        allow_override=True, approver_label=None, description="תיאור",
    )
    wd.remove_gate(s, child(ctx, "second", "gates", "שער ב").id)
    wd.add_gate(s, sid(ctx, "second"), "שער חדש")
    gates = {(g.status, g.name): g for g in the_diff(ctx).stage("second").gates}
    assert set(gates) == {("changed", "שער א מעודכן"), ("removed", "שער ב"), ("added", "שער חדש")}  # rename != remove + add
    changed = gates[("changed", "שער א מעודכן")]
    assert changed.ref == gate_a.lineage
    assert changed.changes == (
        wd.Change("kind", "approval", "checklist"), wd.Change("applies_on", "exit", "entry"),
        wd.Change("name", "שער א", "שער א מעודכן"), wd.Change("description", None, "תיאור"),
        wd.Change("allow_override", False, True), wd.Change("approver_label", "מאשר", None),
    )
    assert gates[("removed", "שער ב")].ref == gate_b.lineage


def test_diff_deliverable_changes(s):
    ctx = diff_base(s)
    wd.update_deliverable(s, child(ctx, "second", "deliverables", "תוצר ב").id, required=True, name="תוצר ב חדש", description="פירוט")
    wd.remove_deliverable(s, child(ctx, "second", "deliverables", "תוצר א").id)
    wd.add_deliverable(s, sid(ctx, "second"), "תוצר ג", required=False)
    items = {(x.status, x.name): x for x in the_diff(ctx).stage("second").deliverables}
    assert set(items) == {("changed", "תוצר ב חדש"), ("removed", "תוצר א"), ("added", "תוצר ג")}
    assert items[("changed", "תוצר ב חדש")].changes == (
        wd.Change("name", "תוצר ב", "תוצר ב חדש"), wd.Change("description", None, "פירוט"), wd.Change("required", False, True),
    )


def test_diff_step_template_changes(s):
    ctx = diff_base(s)
    wd.update_step_template(s, child(ctx, "second", "step_templates", "צעד ב").id, weight=3.5, name="צעד ב חדש")
    wd.update_step_template(s, child(ctx, "second", "step_templates", "צעד א").id, weight=1, description="פירוט")
    wd.add_step_template(s, sid(ctx, "second"), "צעד ג")
    items = {(x.status, x.name): x for x in the_diff(ctx).stage("second").step_templates}
    assert set(items) == {("changed", "צעד ב חדש"), ("changed", "צעד א"), ("added", "צעד ג")}
    assert items[("changed", "צעד ב חדש")].changes == (wd.Change("name", "צעד ב", "צעד ב חדש"), wd.Change("weight", 2.0, 3.5))
    assert items[("changed", "צעד א")].changes == (wd.Change("description", None, "פירוט"), wd.Change("weight", None, 1.0))


def test_diff_item_reordering_is_a_change_of_order(s):
    ctx = diff_base(s)
    wd.move_gate(s, child(ctx, "second", "gates", "שער ב").id, 1)
    wd.move_step_template(s, child(ctx, "second", "step_templates", "צעד ב").id, 1)
    stage = the_diff(ctx).stage("second")
    assert {(g.name, g.changes) for g in stage.gates} == {
        ("שער ב", (wd.Change("order", 2, 1),)), ("שער א", (wd.Change("order", 1, 2),)),
    }
    assert {x.name for x in stage.step_templates} == {"צעד א", "צעד ב"} and stage.deliverables == ()
    assert stage.changes == ()


def test_diff_transitions(s):
    ctx = diff_base(s)
    transitions = wd.describe_version(s.conn, ctx.v2).transitions
    first_to_second = next(tr for tr in transitions if tr.from_key == "first")
    second_to_third = next(tr for tr in transitions if tr.from_key == "second")
    wd.update_transition(s, first_to_second.id, label="תווית", requires_reason=True)
    wd.remove_transition(s, second_to_third.id)
    wd.add_transition(s, sid(ctx, "third"), sid(ctx, "first"), "rework", label="חזרה")
    items = {x.ref: x for x in the_diff(ctx).transitions}
    assert set(items) == {"first>second:advance", "second>third:advance", "third>first:rework"}
    assert items["first>second:advance"].status == "changed"
    assert items["first>second:advance"].changes == (wd.Change("label", None, "תווית"), wd.Change("requires_reason", False, True))
    assert items["second>third:advance"].status == "removed"
    assert (items["third>first:rework"].status, items["third>first:rework"].name) == ("added", "חזרה")
    assert the_diff(ctx).stages == ()


def test_diff_across_several_versions_and_in_reverse(s):
    ctx = diff_base(s)
    wd.update_gate(s, child(ctx, "second", "gates", "שער א").id, name="שער א שונה")
    fourth = wd.add_stage(s, ctx.v2, "רביעי", stage_key="fourth", position=3)
    wd.add_transition(s, sid(ctx, "second"), fourth)
    wd.add_transition(s, fourth, sid(ctx, "third"))
    wd.publish_draft(s, ctx.did)
    v3 = wd.ensure_draft(s, ctx.did)
    wd.remove_stage(s, stage_by_key(s.conn, v3, "second"))  # takes the transitions of "second" with it
    wd.add_transition(s, stage_by_key(s.conn, v3, "first"), stage_by_key(s.conn, v3, "fourth"))
    wd.update_stage(s, stage_by_key(s.conn, v3, "first"), name="ראשון חדש")
    forward = wd.diff_versions(s.conn, ctx.v1, v3)
    assert {x.stage_key for x in forward.added_stages} == {"fourth"} and {x.stage_key for x in forward.removed_stages} == {"second"}
    assert [x.stage_key for x in forward.renamed_stages] == ["first"]
    back = wd.diff_versions(s.conn, v3, ctx.v1)
    assert {x.stage_key for x in back.added_stages} == {"second"} and {x.stage_key for x in back.removed_stages} == {"fourth"}
    assert back.stage("first").changes == (wd.Change("name", "ראשון חדש", "ראשון"),)
    middle = wd.diff_versions(s.conn, ctx.v1, ctx.v2)  # lineage survives the intermediate publish: still a rename
    assert [(g.status, g.name) for g in middle.stage("second").gates] == [("changed", "שער א שונה")]


def test_diff_refuses_other_definitions_and_unknown_versions(s):
    ctx = diff_base(s)
    other = make_linear(s, "אחר")
    refuses("wf_diff_other_definition", wd.diff_versions, s.conn, ctx.v1, other.version_id)
    refuses("entity_not_found", wd.diff_versions, s.conn, ctx.v1, 9999)
    refuses("entity_not_found", wd.diff_versions, s.conn, 9999, ctx.v1)


# ================================================================================================== duplicate / naming


def test_duplicate_definition_creates_an_unpublished_draft_clone(s):
    source = build_lifecycle(s, publish=True)
    wd.update_definition(s, source.definition_id, description="תיאור המקור")
    published = content(s.conn, source.version_id)
    source_draft = wd.ensure_draft(s, source.definition_id)  # an in-progress draft of the source must NOT be copied
    wd.update_stage(s, stage_by_key(s.conn, source_draft, "discovery"), name="בטיוטה בלבד")
    new_id = wd.duplicate_definition(s, source.definition_id, "מחזור פנימי")
    info = wd.get_definition(s.conn, new_id)
    assert (info.name, info.description, info.is_builtin) == ("מחזור פנימי", "תיאור המקור", False)
    assert info.published_version_id is None and info.version_count == 1 and info.instance_count == 0
    draft = wd.get_version(s.conn, info.draft_version_id)
    assert (draft.version_no, draft.status, draft.based_on_version_id) == (1, "draft", None)
    assert content(s.conn, draft.id) == published
    old, new = wd.describe_version(s.conn, source.version_id), wd.describe_version(s.conn, draft.id)
    assert {g.lineage for st in old.stages for g in st.gates}.isdisjoint({g.lineage for st in new.stages for g in st.gates})
    assert wd.diff_versions(s.conn, source.version_id, source_draft).changed_stages  # the source keeps its own draft edit
    assert wd.publish_draft(s, new_id) == draft.id  # valid copies can be published right away
    assert audit_ops(s.conn, "workflow_definition")[-1] == "workflow_duplicated"


def test_duplicate_clears_the_builtin_flag_and_copies_unpublished_or_empty_sources(s):
    builtin = wd.create_definition(s, "מובנה", is_builtin=True)
    stage = wd.add_stage(s, wd.ensure_draft(s, builtin), "שלב יחיד", is_terminal=True)
    copy_id = wd.duplicate_definition(s, builtin, "עותק של מובנה")
    assert not wd.get_definition(s.conn, copy_id).is_builtin
    copied = wd.describe_version(s.conn, wd.get_definition(s.conn, copy_id).draft_version_id)
    assert [x.name for x in copied.stages] == ["שלב יחיד"] and copied.stages[0].id != stage
    empty = wd.create_definition(s, "ריק")
    empty_copy = wd.duplicate_definition(s, empty, "ריק 2")
    assert wd.describe_version(s.conn, wd.get_definition(s.conn, empty_copy).draft_version_id).stages == ()
    archived = make_linear(s, "ישן", publish=True)
    wd.archive_definition(s, archived.definition_id)
    from_archive = wd.duplicate_definition(s, archived.definition_id, "חי")
    assert not wd.get_definition(s.conn, from_archive).archived


def test_duplicate_name_rules_and_atomicity(s, monkeypatch):
    source = make_linear(s, "מקור", publish=True)
    before = row_counts(s.conn)
    refuses("duplicate_name", wd.duplicate_definition, s, source.definition_id, "מקור")
    refuses("required", wd.duplicate_definition, s, source.definition_id, "  ")
    refuses("too_long", wd.duplicate_definition, s, source.definition_id, "x" * 201)
    refuses("entity_not_found", wd.duplicate_definition, s, 9999, "x")
    assert row_counts(s.conn) == before

    def boom(*args, **kwargs):
        raise RuntimeError("disk full")

    monkeypatch.setattr(wd, "_copy_stage_children", boom)  # stages are already copied when this fails
    with pytest.raises(RuntimeError):
        wd.duplicate_definition(s, source.definition_id, "עותק")
    assert row_counts(s.conn) == before and not s.conn.in_transaction


def test_unique_definition_name_policy(s):
    assert wd.unique_definition_name(s.conn, "תהליך") == "תהליך"
    wd.create_definition(s, "תהליך")
    assert wd.unique_definition_name(s.conn, "תהליך") == t("wfdef.name.copy_first", name="תהליך") == "תהליך (עותק)"
    wd.create_definition(s, "תהליך (עותק)")
    assert wd.unique_definition_name(s.conn, "תהליך") == t("wfdef.name.copy_nth", name="תהליך", n=2) == "תהליך (עותק 2)"
    wd.create_definition(s, "תהליך (עותק 2)")
    assert wd.unique_definition_name(s.conn, " תהליך ") == "תהליך (עותק 3)"
    archived = wd.create_definition(s, "ארכיון")
    wd.archive_definition(s, archived)
    assert wd.unique_definition_name(s.conn, "ארכיון") == "ארכיון"
    refuses("required", wd.unique_definition_name, s.conn, "  ")


def test_unique_definition_name_never_exceeds_the_limit(s):
    base = "ש" * 200
    wd.create_definition(s, base)
    first = wd.unique_definition_name(s.conn, base)
    assert len(first) <= 200 and first.endswith("(עותק)") and first != base
    wd.create_definition(s, first)
    second = wd.unique_definition_name(s.conn, base)
    assert len(second) <= 200 and second.endswith("(עותק 2)") and second not in (base, first)


# ================================================================================================== the engine is generic


def test_experiment_shape_is_expressed_with_the_generic_engine(s):
    built = build_experiments(s, publish=True)
    d = wd.describe_version(s.conn, built.version_id)
    assert d.version.status == "published" and wd.validate_draft(s.conn, built.version_id) == []
    assert [st.name for st in d.stages] == [
        "הגדרת מטרת הניסוי", "תכנון הניסוי", "הכנות ואישורים", "כיול ובדיקת מוכנות", "ביצוע הניסוי",
        "עיבוד וניתוח נתונים", "אימות ובקרת תוצאות", "סיכום ותיעוד",
    ]
    assert [st.stage_key for st in d.stages if st.is_optional] == ["prepare", "calibrate"]
    assert [st.stage_key for st in d.stages if st.is_initial] == ["goal"]
    assert [st.stage_key for st in d.stages if st.is_terminal] == ["summarize"]
    order = {st.stage_key: st.position for st in d.stages}
    rework = {(tr.from_key, tr.to_key) for tr in d.transitions if tr.kind == "rework"}
    assert rework == {("verify", "execute"), ("verify", "analyze")}  # stage 7 back to stages 5 and 6
    assert all(order[b] < order[a] for a, b in rework)
    assert {(tr.from_key, tr.to_key) for tr in d.transitions if tr.kind == "branch"} == {("execute", "summarize"), ("verify", "summarize")}
    assert {(tr.from_key, tr.to_key) for tr in d.transitions if tr.kind == "skip"} == {
        ("design", "execute"), ("design", "calibrate"), ("prepare", "execute")
    }
    assert [(tr.from_key, tr.to_key) for tr in d.transitions if tr.kind == "reopen"] == [("summarize", "verify")]
    assert all(tr.requires_reason for tr in d.transitions if tr.kind in ("rework", "reopen", "branch"))
    gates = {g.name: (g.kind, g.applies_on, g.allow_override) for st in d.stages for g in st.gates}
    assert gates == {
        "אישור התחלת ניסוי": ("approval", "exit", True), "מוכנות הציוד": ("checklist", "exit", False),
        "כל הנתונים הגולמיים נשמרו": ("deliverable", "exit", False), "אישור תוצאות": ("approval", "exit", False),
        "מוכנות לסגירה": ("checklist", "entry", True),
    }
    assert {x.name: x.required for st in d.stages for x in st.deliverables} == {
        "תכנית הניסוי": True, "נתונים גולמיים": True, "יומן הרצה": False, "דוח סיכום": True,
    }
    assert [x.weight for x in d.stage("analyze").step_templates] == [2.0, 1.0]
    assert d.stage("design").duration_days == 5 and d.stage("prepare").duration_basis == "workdays"
    assert [f.field_key for f in d.stage("goal").required_fields] == ["hypothesis", "objective"]
    assert d.stage("execute").require_steps_done


def test_lifecycle_shape_is_expressed_with_the_same_engine(s):
    built = build_lifecycle(s, publish=True)
    d = wd.describe_version(s.conn, built.version_id)
    assert len(d.stages) == 7 and wd.validate_draft(s.conn, built.version_id) == []
    assert [st.stage_key for st in d.stages if st.is_optional] == ["market", "tender", "contract"]
    skips = {(tr.from_key, tr.to_key) for tr in d.transitions if tr.kind == "skip"}
    assert ("discovery", "trials") in skips  # skips two optional stages at once
    assert ("trials", "delivery") in skips
    assert ("launch", "launch") in {(tr.from_key, tr.to_key) for tr in d.transitions if tr.kind == "rework"}
    assert {g.kind for st in d.stages for g in st.gates} == {"approval", "deliverable"}
    assert d.stage("tender").gates[0].allow_override is False and d.stage("trials").gates[0].allow_override is True
    assert d.stage("contract").deliverables[0].required


def test_a_brand_new_kind_of_work_needs_no_engine_change(s):
    purchase = make_linear(s, "רכש", ("בקשה", "הצעות מחיר", "אישור", "הזמנה", "קבלה"), publish=True)
    simulation = make_linear(s, "סימולציה", ("מודל", "הרצה", "ניתוח"), publish=True)
    for built, stages in ((purchase, 5), (simulation, 3)):
        assert len(wd.describe_version(s.conn, built.version_id).stages) == stages
    assert {d.name for d in wd.list_definitions(s.conn)} == {"רכש", "סימולציה"}


# ================================================================================================== atomicity


def _boom(*args, **kwargs):
    raise RuntimeError("disk full")


def test_clone_failure_leaves_no_partial_draft(s, monkeypatch):
    built = build_experiments(s, publish=True)
    before = row_counts(s.conn)
    monkeypatch.setattr(wd, "_copy_stage_children", _boom)  # runs after the stages were copied
    with pytest.raises(RuntimeError):
        wd.ensure_draft(s, built.definition_id)
    assert row_counts(s.conn) == before and wd.draft_version(s.conn, built.definition_id) is None
    assert not s.conn.in_transaction


def test_add_stage_is_atomic_when_a_later_step_fails(s, monkeypatch):
    v, ids = chain(s)
    before_rows, before = row_counts(s.conn), content(s.conn, v)
    monkeypatch.setattr(wd, "_place", _boom)
    with pytest.raises(RuntimeError):
        wd.add_stage(s, v, "חדש", position=1, is_initial=True)  # already moved the initial flag and inserted the row
    assert row_counts(s.conn) == before_rows and content(s.conn, v) == before


def test_remove_stage_is_atomic_when_a_later_step_fails(s, monkeypatch):
    built = build_experiments(s)
    before_rows, before = row_counts(s.conn), content(s.conn, built.version_id)
    monkeypatch.setattr(wd, "_compact", _boom)
    with pytest.raises(RuntimeError):
        wd.remove_stage(s, built.stages["execute"])
    assert row_counts(s.conn) == before_rows and content(s.conn, built.version_id) == before


def test_move_is_atomic_when_the_audit_write_fails(s, monkeypatch):
    v, ids = chain(s)
    before = content(s.conn, v)
    monkeypatch.setattr(s, "record", _boom)
    with pytest.raises(RuntimeError):
        wd.move_stage(s, ids[2], 1)
    assert content(s.conn, v) == before


# ================================================================================================== read-only sessions

RO_CALLS = {
    "create_definition": lambda s: wd.create_definition(s, "x"),
    "update_definition": lambda s: wd.update_definition(s, 1, name="x"),
    "rename_definition": lambda s: wd.rename_definition(s, 1, "x"),
    "archive_definition": lambda s: wd.archive_definition(s, 1),
    "restore_definition": lambda s: wd.restore_definition(s, 1),
    "ensure_draft": lambda s: wd.ensure_draft(s, 1),
    "discard_draft": lambda s: wd.discard_draft(s, 1),
    "set_draft_notes": lambda s: wd.set_draft_notes(s, 1, "x"),
    "publish_draft": lambda s: wd.publish_draft(s, 1),
    "duplicate_definition": lambda s: wd.duplicate_definition(s, 1, "x"),
    "add_stage": lambda s: wd.add_stage(s, 1, "x"),
    "update_stage": lambda s: wd.update_stage(s, 1, name="x"),
    "move_stage": lambda s: wd.move_stage(s, 1, 1),
    "remove_stage": lambda s: wd.remove_stage(s, 1),
    "add_transition": lambda s: wd.add_transition(s, 1, 2),
    "update_transition": lambda s: wd.update_transition(s, 1, label="x"),
    "move_transition": lambda s: wd.move_transition(s, 1, 1),
    "remove_transition": lambda s: wd.remove_transition(s, 1),
    "add_gate": lambda s: wd.add_gate(s, 1, "x"),
    "update_gate": lambda s: wd.update_gate(s, 1, name="x"),
    "move_gate": lambda s: wd.move_gate(s, 1, 1),
    "remove_gate": lambda s: wd.remove_gate(s, 1),
    "add_deliverable": lambda s: wd.add_deliverable(s, 1, "x"),
    "update_deliverable": lambda s: wd.update_deliverable(s, 1, name="x"),
    "move_deliverable": lambda s: wd.move_deliverable(s, 1, 1),
    "remove_deliverable": lambda s: wd.remove_deliverable(s, 1),
    "add_step_template": lambda s: wd.add_step_template(s, 1, "x"),
    "update_step_template": lambda s: wd.update_step_template(s, 1, name="x"),
    "move_step_template": lambda s: wd.move_step_template(s, 1, 1),
    "remove_step_template": lambda s: wd.remove_step_template(s, 1),
    "add_required_field": lambda s: wd.add_required_field(s, 1, 1),
    "remove_required_field": lambda s: wd.remove_required_field(s, 1, 1),
    "set_required_fields": lambda s: wd.set_required_fields(s, 1, []),
}


def test_every_mutator_refuses_a_read_only_session(ro_session):
    assert set(RO_CALLS) == set(wd.MUTATORS)
    before = row_counts(ro_session.conn)
    for call in RO_CALLS.values():
        with pytest.raises(ReadOnlyWorkspace):
            call(ro_session)
    assert row_counts(ro_session.conn) == before


def test_reads_work_in_a_read_only_session_and_write_nothing(make_workspace):
    path = make_workspace(seed=None)
    rw = ws.open_workspace(path, read_only=False, actor="בודק")
    built = build_experiments(rw, publish=True)
    wd.ensure_draft(rw, built.definition_id)
    rw.close()
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    ro = ws.open_workspace(path, read_only=True, actor="בודק")
    try:
        definitions = wd.list_definitions(ro.conn)
        assert [d.name for d in definitions] == ["ניהול ניסויים"]
        did = definitions[0].id
        versions = wd.list_versions(ro.conn, did)
        assert [v.status for v in versions] == ["published", "draft"]
        assert wd.latest_published(ro.conn, did).id == versions[0].id and wd.draft_version(ro.conn, did).id == versions[1].id
        assert len(wd.describe_version(ro.conn, versions[0].id).stages) == 8
        assert wd.validate_draft(ro.conn, versions[0].id) == []
        assert wd.diff_versions(ro.conn, versions[0].id, versions[1].id).is_empty
    finally:
        ro.close()
    assert hashlib.sha256(path.read_bytes()).hexdigest() == digest


# ================================================================================================== catalog


def test_catalog_covers_problems_operations_labels_and_errors():
    for code in wd.PROBLEM_CODES:
        assert f"wfdef.problem.{code}" in STRINGS
    for operation in wd.AUDIT_OPERATIONS:
        assert f"audit.op.{operation}" in STRINGS
    assert len(wd.AUDIT_OPERATIONS) == len(set(wd.AUDIT_OPERATIONS)) == 33
    for prefix, values in [
        ("wfdef.kind", wd.TRANSITION_KINDS), ("wfdef.gate_kind", wd.GATE_KINDS), ("wfdef.applies_on", wd.GATE_APPLIES_ON),
        ("wfdef.status", wd.VERSION_STATUSES), ("wfdef.basis", wd.DURATION_BASES),
        ("wfdef.element", ("stage", "gate", "deliverable", "step_template", "transition", "required_field")),
        ("wfdef.diff", ("added", "removed", "changed", "moved")),
    ]:
        for value in values:
            assert f"{prefix}.{value}" in STRINGS, (prefix, value)
    from researchmanager.core import workflow_defs_diff as diff

    fields = (*diff.STAGE_FIELDS, *diff.GATE_FIELDS, *diff.DELIVERABLE_FIELDS, *diff.STEP_FIELDS, *diff.TRANSITION_FIELDS, "order")
    for field in fields:
        assert f"wfdef.diff.field.{field}" in STRINGS, field


def test_every_error_code_raised_by_the_builder_has_a_message():
    import pathlib

    folder = pathlib.Path(wd.__file__).parent
    source = "".join(
        (folder / name).read_text(encoding="utf-8")
        for name in ("workflow_defs.py", "workflow_defs_diff.py", "workflow_defs_model.py", "workflow_defs_validate.py")
    )
    codes = set(re.findall(r'"(wf_[a-z_]+)"', source))
    assert {"wf_version_not_draft", "wf_draft_invalid", "wf_diff_other_definition", "wf_limit_reached"} <= codes
    for code in codes:
        assert f"error.{code}" in STRINGS, code
        assert re.search(r"[֐-׿]", STRINGS[f"error.{code}"])


def test_problem_messages_format_with_and_without_parameters():
    for code in wd.PROBLEM_CODES:
        bare = wd.Problem(code, None, "technical detail")
        full = wd.Problem(code, "stage_1", "technical detail", (("stage", "שלב א"), ("other", "שלב ב"), ("kind", "rework"), ("what", "gate")))
        for problem in (bare, full):
            text = problem.message()
            assert text and "{" not in text and re.search(r"[֐-׿]", text)
    transition = wd.Problem("transition_not_forward", "a", "d", (("stage", "שלב א"), ("other", "שלב ב"), ("kind", "advance")))
    assert "שלב ב" in transition.message() and t("wfdef.kind.advance") in transition.message()


def test_every_audit_operation_written_by_a_broad_session_is_in_the_catalog(s):
    built = build_experiments(s, publish=True)
    wd.ensure_draft(s, built.definition_id)
    wd.discard_draft(s, built.definition_id)
    wd.duplicate_definition(s, built.definition_id, "עותק")
    d2 = wd.ensure_draft(s, built.definition_id)
    stage = stage_by_key(s.conn, d2, "goal")
    wd.update_definition(s, built.definition_id, description="x")
    gate = wd.add_gate(s, stage, "שער")
    wd.move_gate(s, gate, 1)
    wd.update_gate(s, gate, name="שער ב")
    wd.remove_gate(s, gate)
    deliverable = wd.add_deliverable(s, stage, "תוצר")
    wd.update_deliverable(s, deliverable, name="תוצר ב")
    wd.move_deliverable(s, deliverable, 1)
    wd.remove_deliverable(s, deliverable)
    step = wd.add_step_template(s, stage, "צעד")
    wd.update_step_template(s, step, name="צעד ב")
    wd.move_step_template(s, step, 1)
    wd.remove_step_template(s, step)
    wd.set_draft_notes(s, d2, "הערה")
    wd.publish_draft(s, built.definition_id)  # retires the first published version
    d3 = wd.ensure_draft(s, built.definition_id)
    wd.move_stage(s, stage_by_key(s.conn, d3, "goal"), 2)
    wd.archive_definition(s, built.definition_id)
    wd.restore_definition(s, built.definition_id)
    written = {
        r[0]
        for r in s.conn.execute("SELECT DISTINCT operation FROM audit_log WHERE operation LIKE 'workflow%'")
    }
    assert written and written <= set(wd.AUDIT_OPERATIONS)
    assert all(f"audit.op.{op}" in STRINGS for op in written)
    assert {"workflow_created", "workflow_published", "workflow_retired", "workflow_duplicated", "workflow_draft_discarded"} <= written


# ================================================================================================== review hardening
# Regression tests for the defects an independent review found (huge weights, path-like text, invisible names,
# position gaps after remove_stage, over-long generated keys, archived work types, out-of-range ids).

FLOAT_MAX_INT = int(sys.float_info.max)  # the largest integer that is still a finite float


# ------------------------------------------------------------------------------------------------ weights


@pytest.mark.parametrize(
    "weight",
    [
        pytest.param(10**400, id="400-digits"),
        pytest.param(-(10**400), id="negative-400-digits"),
        pytest.param(10**4000, id="4000-digits"),
        pytest.param(2**1024, id="2**1024"),
        pytest.param(FLOAT_MAX_INT + 2**970, id="rounds-up-to-infinity"),
        pytest.param(-FLOAT_MAX_INT, id="negative-largest-float"),
    ],
)
def test_integer_weights_beyond_the_float_range_are_refused_not_crashed_on(s, weight):
    v, (a, *_rest) = linear(s)
    step = wd.add_step_template(s, a, "צעד קיים", weight=2)
    before = row_counts(s.conn)
    refuses("invalid_value", wd.add_step_template, s, a, "חדש", weight=weight)
    refuses("invalid_value", wd.update_step_template, s, step, weight=weight)
    assert row_counts(s.conn) == before
    assert wd.describe_version(s.conn, v).stages[0].step_templates[0].weight == 2.0


@pytest.mark.parametrize("weight", [FLOAT_MAX_INT, 10**308, sys.float_info.max, sys.float_info.min, 5e-324, 1])
def test_the_largest_and_smallest_finite_weights_are_accepted(s, weight):
    v, (a, *_rest) = linear(s)
    wd.add_step_template(s, a, "צעד", weight=weight)
    stored = wd.describe_version(s.conn, v).stages[0].step_templates[0].weight
    assert stored == float(weight) and stored > 0


@pytest.mark.parametrize(
    ("value", "expected"),
    [(1, 1.0), (0.5, 0.5), (10**308, 1e308), (FLOAT_MAX_INT, sys.float_info.max), (5e-324, 5e-324)],
)
def test_positive_finite_accepts_real_positive_numbers(value, expected):
    assert positive_finite(value) == expected and type(positive_finite(value)) is float


@pytest.mark.parametrize(
    "value",
    [0, 0.0, -0.0, -1, -1e-300, float("nan"), float("inf"), float("-inf"), 10**400, -(10**400), 2**1024, True, False,
     None, "1", b"1", [1], (1,), {"a": 1}, 1 + 0j, object()],
)
def test_positive_finite_never_raises_and_refuses_everything_else(value):
    assert positive_finite(value) is None


# ------------------------------------------------------------------------------------------------ path-like text

PATH_LIKE = [
    "ראו https://wiki.example.org/protocol", "הנתיב C:\\Data\\raw", "יחס A:/B", "file:///protocols/p1.pdf",
    "../shared/template", "\\\\labserver\\protocols", "//server/share/x", "קובץ:C:\\secret\\x", "שלבC:\\x",
    "x=C:\\y", "קובץhttp://x.y", "javascript:alert(1)", "\\\\?\\C:\\x", "/etc/passwd/", "ｃ：＼ｘ",  # full-width
    "ｈｔｔｐ：／／x.y", "／／server／share",
]
MULTILINE_PATH_LIKE = ["שורה ראשונה\n/etc/passwd/", "טקסט\nfile:x", "א\n..\\ב", "א\n\nC:\\x", "x\n//srv/share", "תיאור\ncmd http://x.y"]
ORDINARY = [
    "יחס 3:1", "בין 10:30 ל-11:00", "A/B", "מה/מי", "10 / 20", "v1.2.3", "a:b", "http", "1/2/3", "C:", "פרק 3: מבוא",
    ".. y", "...", "ו//או", "// הערה", "100%", "x@y", "{name} %s ${HOME}", "ref1:/x", "abcC:\\x", "\u200fמימין\u200e",
    "שָׁלוֹם", "emoji 🙂", "<script>alert(1)</script>", "'; DROP TABLE stage_def; --",
]


@pytest.mark.parametrize("text", PATH_LIKE)
def test_looks_like_resource_detects_paths_urls_and_their_lookalikes(text):
    assert looks_like_resource(text) and wd.text_problem(text) == "path" and wd.text_problem(text, paths=False) is None


@pytest.mark.parametrize("text", ORDINARY)
def test_ordinary_text_is_not_mistaken_for_a_resource(text):
    assert not looks_like_resource(text) and wd.text_problem(text) is None


@pytest.mark.parametrize("text", MULTILINE_PATH_LIKE, ids=ascii)
def test_every_line_of_a_long_text_is_judged_on_its_own(s, text):
    assert looks_like_resource(text)
    v, (a, *_rest) = linear(s)
    refuses("wf_path_like_text", wd.update_stage, s, a, entry_criteria=text)
    refuses("wf_path_like_text", wd.create_definition, s, "תהליך חדש", text)
    # a one-line field refuses the newline first, as a control character
    refuses("invalid_value", wd.update_stage, s, a, owner_label=text)
    ok = "שורה\nשורה שנייה: 10:30\nA/B ויחס 3:1\n// הערה"
    wd.update_stage(s, a, entry_criteria=ok)
    assert wd.describe_version(s.conn, v).stages[0].entry_criteria == ok


def _text_setters(s):
    """Every builder entry point that stores user text: ``{label: callable(text)}`` (each call tries to store it)."""
    built = make_linear(s, "מקור הטקסטים", ("א", "ב", "ג"))
    v, (a, b, _c) = built.version_id, list(built.stages.values())
    gate = wd.add_gate(s, a, "שער קיים")
    deliverable = wd.add_deliverable(s, a, "תוצר קיים")
    step = wd.add_step_template(s, a, "צעד קיים")
    tr = wd.add_transition(s, b, a, "rework")
    counter = iter(range(10_000))

    def fresh() -> str:
        return f"שם חדש {next(counter)}"

    return {
        "definition.name": lambda x: wd.create_definition(s, x),
        "definition.description": lambda x: wd.create_definition(s, fresh(), x),
        "definition.rename": lambda x: wd.update_definition(s, built.definition_id, name=x),
        "definition.update_description": lambda x: wd.update_definition(s, built.definition_id, description=x),
        "definition.duplicate": lambda x: wd.duplicate_definition(s, built.definition_id, x),
        "definition.unique_name": lambda x: wd.unique_definition_name(s.conn, x),
        "stage.name": lambda x: wd.add_stage(s, v, x),
        "stage.update_name": lambda x: wd.update_stage(s, a, name=x),
        **{
            f"stage.{field}": (lambda x, field=field: wd.add_stage(s, v, fresh(), **{field: x}))
            for field in ("description", "owner_label", "reviewer_label", "entry_criteria", "exit_criteria")
        },
        **{
            f"stage.update_{field}": (lambda x, field=field: wd.update_stage(s, a, **{field: x}))
            for field in ("description", "owner_label", "reviewer_label", "entry_criteria", "exit_criteria")
        },
        "gate.name": lambda x: wd.add_gate(s, a, x),
        "gate.description": lambda x: wd.add_gate(s, a, fresh(), description=x),
        "gate.approver": lambda x: wd.add_gate(s, a, fresh(), approver_label=x),
        "gate.update": lambda x: wd.update_gate(s, gate, name=x),
        "deliverable.name": lambda x: wd.add_deliverable(s, a, x),
        "deliverable.description": lambda x: wd.add_deliverable(s, a, fresh(), description=x),
        "deliverable.update": lambda x: wd.update_deliverable(s, deliverable, description=x),
        "step.name": lambda x: wd.add_step_template(s, a, x),
        "step.description": lambda x: wd.add_step_template(s, a, fresh(), description=x),
        "step.update": lambda x: wd.update_step_template(s, step, name=x),
        "transition.label": lambda x: wd.add_transition(s, a, b, "advance", label=x),
        "transition.update": lambda x: wd.update_transition(s, tr, label=x),
    }


def test_every_text_entry_point_refuses_path_like_text_and_writes_nothing(s):
    setters = _text_setters(s)
    assert len(setters) >= 30
    for label, store_it in setters.items():
        for text in PATH_LIKE:
            before = row_counts(s.conn)
            with pytest.raises(ValidationError) as err:
                store_it(text)
            assert err.value.code == "wf_path_like_text", (label, text, err.value.code)
            assert err.value.params["field"] and row_counts(s.conn) == before, (label, text)
            message = err.value.user_message()
            assert message != t("error.unexpected") and re.search(r"[֐-׿]", message) and "{" not in message


def test_every_text_entry_point_accepts_ordinary_text(s, monkeypatch):
    for key in ("stages", "gates", "deliverables", "step_templates", "transitions"):
        monkeypatch.setitem(wd.LIMITS, key, 10_000)  # the setters add many items
    setters = _text_setters(s)
    for label, store_it in setters.items():
        for text in ORDINARY:
            try:
                store_it(text)
            except ValidationError as exc:  # only "this name is already taken" style refusals are acceptable
                assert exc.code in {"duplicate_name", "wf_duplicate_transition", "wf_stage_key_taken"}, (label, text, exc)


def test_version_notes_are_not_template_content_and_may_mention_a_path(s):
    built = make_linear(s, "הערות", publish=True)
    draft = wd.ensure_draft(s, built.definition_id)
    note = "הוחלף לפי הפרוטוקול ב-C:\\lab\\protocols ובכתובת https://wiki.example.org/p7"
    wd.set_draft_notes(s, draft, note)
    assert wd.get_version(s.conn, draft).notes == note
    wd.publish_draft(s, built.definition_id, notes=note + " (סופי)")
    assert wd.get_version(s.conn, draft).notes == note + " (סופי)"
    refuses("invalid_value", wd.set_draft_notes, s, wd.ensure_draft(s, built.definition_id), "a\x00b")  # other rules stay


# ------------------------------------------------------------------------------------------------ invisible text

INVISIBLE = ["\u200b", "\u200e", "\u200f", "\u200c\u200d", "\u2060", "\ufeff", "\u200f\u200e\u200f", "\u00ad", "\u3164",
             "\u2800", "\u0301", "\u05b0", "\u2003", " \u200b ", "\u200b\n\u200b", "\U000e0041", "\u061c"]


@pytest.mark.parametrize("blank", INVISIBLE, ids=[ascii(x) for x in INVISIBLE])
def test_text_made_only_of_invisible_characters_is_empty(s, blank):
    assert is_blank(blank)
    built = make_linear(s, "ריק", ("א", "ב"))
    a = next(iter(built.stages.values()))
    gate = wd.add_gate(s, a, "שער")
    before = row_counts(s.conn)
    for call in (
        lambda: wd.create_definition(s, blank),
        lambda: wd.update_definition(s, built.definition_id, name=blank),
        lambda: wd.duplicate_definition(s, built.definition_id, blank),
        lambda: wd.unique_definition_name(s.conn, blank),
        lambda: wd.add_stage(s, built.version_id, blank),
        lambda: wd.update_stage(s, a, name=blank),
        lambda: wd.add_gate(s, a, blank),
        lambda: wd.update_gate(s, gate, name=blank),
        lambda: wd.add_deliverable(s, a, blank),
        lambda: wd.add_step_template(s, a, blank),
    ):
        refuses("required", call)
    assert row_counts(s.conn) == before


@pytest.mark.parametrize("blank", INVISIBLE, ids=[ascii(x) for x in INVISIBLE])
def test_optional_text_of_invisible_characters_is_stored_as_none(s, blank):
    built = make_linear(s, "אופציונלי", ("א", "ב"))
    a = next(iter(built.stages.values()))
    wd.update_stage(s, a, description="יש תיאור", owner_label="יש אחראי")
    wd.update_stage(s, a, description=blank, owner_label=blank)
    stage = wd.describe_version(s.conn, built.version_id).stages[0]
    assert (stage.description, stage.owner_label) == (None, None)
    did = wd.create_definition(s, "יש תיאור לתהליך", blank)
    assert wd.get_definition(s.conn, did).description is None


def test_invisible_characters_next_to_real_text_are_kept(s):
    did = wd.create_definition(s, "\u200fניסוי\u200e")
    assert wd.get_definition(s.conn, did).name == "\u200fניסוי\u200e"
    assert not is_blank("\u200bא") and not is_blank("\u05b0\u05d0") and not is_blank(".")


def test_the_validator_reports_raw_rows_whose_names_are_only_invisible(s):
    built = make_linear(s, "גולמי", ("א", "ב"))
    a = next(iter(built.stages.values()))
    gate = wd.add_gate(s, a, "שער")
    s.conn.execute("UPDATE stage_def SET name = ? WHERE id = ?", ("\u200b\u200f", a))  # the database check is weaker
    s.conn.execute("UPDATE gate_def SET name = ? WHERE id = ?", ("\ufeff", gate))
    problems = [(p.code, p.params) for p in wd.validate_draft(s.conn, built.version_id)]
    assert [c for c, _ in problems].count("empty_name") == 2
    refuses("wf_draft_invalid", wd.publish_draft, s, built.definition_id)


# ------------------------------------------------------------------------------------------------ same name

TWINS = ["ניסוי\u200f", "\u200eניסוי", "ני\u200bסוי", "ניסוי\ufeff", "ניסוי\u200c", "\u2060ניסוי\u2060", "ניסוי\u00ad", "נִיסּוּי",
         "ניסוי ", "\u200f ניסוי"]


@pytest.mark.parametrize("twin", TWINS, ids=[ascii(x) for x in TWINS])
def test_names_differing_only_by_invisible_marks_niqqud_or_case_are_the_same_live_name(s, twin):
    first = wd.create_definition(s, "ניסוי")
    other = wd.create_definition(s, "אחר")
    before = row_counts(s.conn)
    refuses("duplicate_name", wd.create_definition, s, twin)
    refuses("duplicate_name", wd.update_definition, s, other, name=twin)
    refuses("duplicate_name", wd.duplicate_definition, s, other, twin)
    assert row_counts(s.conn) == before
    assert wd.unique_definition_name(s.conn, twin) == t("wfdef.name.copy_first", name=twin.strip())
    assert name_key(twin) == name_key("ניסוי")
    wd.archive_definition(s, first)  # an archived definition does not hold the name ...
    again = wd.create_definition(s, twin)
    refuses("duplicate_name", wd.restore_definition, s, first)  # ... but restoring it would clash with the new one
    assert wd.get_definition(s.conn, again).name == twin.strip()


def test_unique_definition_name_skips_names_taken_by_invisible_twins(s):
    wd.create_definition(s, "תהליך")
    wd.create_definition(s, "תהליך\u200f (עותק)")
    unique = wd.unique_definition_name(s.conn, "\u200eתהליך")
    assert unique == "\u200eתהליך (עותק 2)" and name_key(unique) == name_key("תהליך (עותק 2)")


def test_stage_names_that_differ_only_by_invisible_marks_are_duplicates_for_the_validator(s):
    v = wd.ensure_draft(s, wd.create_definition(s, "כפולים"))
    a = wd.add_stage(s, v, "שלב")
    b = wd.add_stage(s, v, "שלב\u200f", is_terminal=True)
    wd.add_transition(s, a, b, "advance")
    assert [p.code for p in wd.validate_draft(s.conn, v)] == ["duplicate_stage_name"]


def test_name_key_is_a_pure_function_of_the_visible_name():
    assert name_key(None) == "" and name_key("") == "" and name_key("\u200b") == ""
    assert name_key("ABC") == name_key("abc") == name_key("a\u200bbc")
    assert name_key("ך") == name_key("כ") and name_key("a b") != name_key("ab")


# ------------------------------------------------------------------------------------------------ positions


def dense(conn, version_id: int) -> None:
    """Every ordered collection of a version is numbered 1..n without gaps or repeats."""
    assert positions(conn, version_id) == list(range(1, len(positions(conn, version_id)) + 1))
    for table, parent in (("transition_def", "from_stage_id"), ("gate_def", "stage_id"),
                          ("deliverable_def", "stage_id"), ("step_template", "stage_id")):
        groups: dict[int, list[int]] = {}
        for r in conn.execute(f"SELECT {parent} AS p, position FROM {table} WHERE version_id = ? ORDER BY position, id", (version_id,)):  # noqa: S608
            groups.setdefault(r["p"], []).append(r["position"])
        for parent_id, got in groups.items():
            assert got == list(range(1, len(got) + 1)), (table, parent_id, got)


def test_removing_a_stage_keeps_the_positions_of_other_stages_transitions_dense(s):
    built = make_linear(s, "צפיפות", ("א", "ב", "ג", "ד"))
    a, b, c, d = built.stages.values()
    wd.add_transition(s, a, c, "skip")
    wd.add_transition(s, a, d, "skip")
    wd.remove_stage(s, b)  # a>b (position 1) leaves with b
    dense(s.conn, built.version_id)
    assert [(x.to_key, x.position) for x in wd.describe_version(s.conn, built.version_id).transitions_from("stage_1")] == [
        ("stage_3", 1), ("stage_4", 2)]
    new = wd.add_transition(s, a, d, "branch")
    assert s.conn.execute("SELECT position FROM transition_def WHERE id = ?", (new,)).fetchone()[0] == 3
    dense(s.conn, built.version_id)


@pytest.mark.parametrize("victim", ["goal", "design", "prepare", "calibrate", "execute", "analyze", "verify", "summarize"])
def test_removing_any_stage_of_the_experiment_shape_leaves_everything_dense(s, victim):
    built = build_experiments(s)
    dense(s.conn, built.version_id)
    before = {st.stage_key: [t_.position for t_ in wd.describe_version(s.conn, built.version_id).transitions_from(st.stage_key)]
              for st in wd.describe_version(s.conn, built.version_id).stages}
    wd.remove_stage(s, built.stages[victim])
    dense(s.conn, built.version_id)
    after = wd.describe_version(s.conn, built.version_id)
    assert victim not in after.stage_keys()
    for key, old in before.items():
        if key != victim:
            assert [t_.position for t_ in after.transitions_from(key)] == list(range(1, len(after.transitions_from(key)) + 1))
            assert len(after.transitions_from(key)) <= len(old)


def test_removing_a_stage_with_a_self_loop_and_entries_from_later_stages(s):
    built = make_linear(s, "לולאות", ("א", "ב", "ג"))
    a, b, c = built.stages.values()
    wd.add_transition(s, b, b, "rework")
    wd.add_transition(s, c, b, "rework")
    wd.add_transition(s, c, a, "rework")
    wd.add_transition(s, b, a, "rework", position=1)
    dense(s.conn, built.version_id)
    wd.remove_stage(s, b)
    dense(s.conn, built.version_id)
    left = wd.describe_version(s.conn, built.version_id)
    assert [(x.from_key, x.to_key, x.kind, x.position) for x in left.transitions] == [("stage_3", "stage_1", "rework", 1)]


def test_removing_a_stage_is_atomic_for_the_renumbering_too(s, monkeypatch):
    built = make_linear(s, "אטומי", ("א", "ב", "ג", "ד"))
    a, b, c, d = built.stages.values()
    wd.add_transition(s, a, c, "skip")
    wd.add_transition(s, a, d, "skip")
    before = row_counts(s.conn)
    snapshot = [tuple(r) for r in s.conn.execute("SELECT id, from_stage_id, to_stage_id, position FROM transition_def ORDER BY id")]
    real = wd._compact

    def boom(conn, table, scope):
        if table == "transition_def":
            raise RuntimeError("forced")
        return real(conn, table, scope)

    monkeypatch.setattr(wd, "_compact", boom)
    with pytest.raises(RuntimeError):
        wd.remove_stage(s, b)
    assert row_counts(s.conn) == before
    assert [tuple(r) for r in s.conn.execute("SELECT id, from_stage_id, to_stage_id, position FROM transition_def ORDER BY id")] == snapshot


# ------------------------------------------------------------------------------------------------ generated stage keys

LONGEST_KEY = "stage_" + "9" * 58  # 64 characters, the longest legal key


def test_a_generated_stage_key_never_exceeds_the_key_pattern(s):
    built = make_linear(s, "מפתח ארוך", ("א",))
    wd.add_stage(s, built.version_id, "ארוך", stage_key=LONGEST_KEY)
    generated = []
    for index in range(4):
        new_id = wd.add_stage(s, built.version_id, f"הבא {index}")
        generated.append(s.conn.execute("SELECT stage_key FROM stage_def WHERE id = ?", (new_id,)).fetchone()[0])
    assert all(wd.STAGE_KEY_RE.fullmatch(k) for k in generated), generated
    # the first generated key of the definition is stage_1 (made by make_linear); then the smallest unused numbers
    assert generated == ["stage_2", "stage_3", "stage_4", "stage_5"]
    assert len(set(keys(s.conn, built.version_id))) == len(keys(s.conn, built.version_id))
    assert validate_has_no_bad_key(s, built.version_id)


def validate_has_no_bad_key(s, version_id: int) -> bool:
    return "bad_stage_key" not in {p.code for p in wd.validate_draft(s.conn, version_id)}


def test_the_key_fallback_never_reuses_a_number_any_version_used(s):
    built = make_linear(s, "היסטוריה", ("א", "ב", "ג"), publish=True)  # stage_1..3 in the published version
    draft = wd.ensure_draft(s, built.definition_id)
    wd.remove_stage(s, stage_by_key(s.conn, draft, "stage_2"))
    wd.add_stage(s, draft, "ארוך", stage_key=LONGEST_KEY)
    wd.add_stage(s, draft, "חמש", stage_key="stage_5")
    fresh = []
    for index in range(3):
        new_id = wd.add_stage(s, draft, f"חדש {index}")
        fresh.append(s.conn.execute("SELECT stage_key FROM stage_def WHERE id = ?", (new_id,)).fetchone()[0])
    assert fresh == ["stage_4", "stage_6", "stage_7"]  # 1, 2, 3 and 5 were used by some version; 2 is NOT handed out again


def test_the_longest_generated_key_that_still_fits_is_used_as_is(s):
    built = make_linear(s, "גבול", ("א",))
    wd.add_stage(s, built.version_id, "קצר מהארוך", stage_key="stage_" + "9" * 57)  # 63 characters
    new_id = wd.add_stage(s, built.version_id, "הבא")
    key = s.conn.execute("SELECT stage_key FROM stage_def WHERE id = ?", (new_id,)).fetchone()[0]
    assert key == "stage_1" + "0" * 57 and len(key) == 64 and wd.STAGE_KEY_RE.fullmatch(key)
    after = wd.add_stage(s, built.version_id, "ואחריו")  # now 10**57 + 1 is the maximum: still 64 characters
    assert s.conn.execute("SELECT stage_key FROM stage_def WHERE id = ?", (after,)).fetchone()[0] == "stage_1" + "0" * 56 + "1"


def test_bad_explicit_keys_report_a_bounded_technical_detail(s):
    v = wd.ensure_draft(s, wd.create_definition(s, "פרטים"))
    err = refuses("wf_bad_stage_key", wd.add_stage, s, v, "ש", stage_key="X" * 100_000)
    assert len(err.detail) <= 130 and "\n" not in err.detail


# ------------------------------------------------------------------------------------------------ archived work types


def archive_type(s, work_type_id: int) -> None:
    wt.archive_work_type(s, work_type_id)


def test_a_field_of_an_archived_work_type_cannot_be_newly_required(s):
    type_id, fields = make_work_type(s, "סוג בארכיון", ("alpha", "beta"))
    v, (a, b, _c) = linear(s)
    archive_type(s, type_id)
    before = row_counts(s.conn)
    err = refuses("archived_ref", wd.add_required_field, s, a, fields["alpha"])
    assert err.params == {"entity": "work_type", "id": type_id}
    refuses("archived_ref", wd.set_required_fields, s, a, [fields["alpha"], fields["beta"]])
    assert row_counts(s.conn) == before and wd.describe_version(s.conn, v).stages[0].required_fields == ()
    wt.restore_work_type(s, type_id)  # restoring the type makes its fields assignable again
    wd.add_required_field(s, a, fields["alpha"])
    assert [f.field_key for f in wd.describe_version(s.conn, v).stages[0].required_fields] == ["alpha"]


def test_a_requirement_that_became_stale_is_kept_by_set_required_fields_and_reported_by_validation(s):
    type_id, fields = make_work_type(s, "סוג", ("alpha", "beta"))
    _other_type, other = make_work_type(s, "סוג שני", ("gamma",))
    v, (a, b, c) = linear(s)
    wd.set_required_fields(s, a, [fields["alpha"], fields["beta"]])
    archive_type(s, type_id)
    info = wd.describe_version(s.conn, v).stages[0].required_fields
    assert all(f.work_type_archived and not f.archived and f.unavailable for f in info)
    problems = wd.validate_draft(s.conn, v)
    assert [(p.code, p.stage_key) for p in problems] == [("required_field_archived", "stage_1")] * 2
    assert all("שדה" in p.message() and "ארכיון" in p.message() for p in problems)
    # the editor may save the list again with an unrelated change: the stale entries stay, the new one is checked
    wd.set_required_fields(s, a, [fields["alpha"], fields["beta"], other["gamma"]])
    assert sorted(f.field_key for f in wd.describe_version(s.conn, v).stages[0].required_fields) == ["alpha", "beta", "gamma"]
    wd.set_required_fields(s, a, [other["gamma"]])  # dropping them is always possible
    assert wd.validate_draft(s.conn, v) == []


def test_publishing_is_blocked_while_a_required_field_belongs_to_an_archived_work_type(s):
    type_id, fields = make_work_type(s, "סוג", ("alpha",))
    built = make_linear(s, "חסימה")
    first = next(iter(built.stages.values()))
    wd.add_required_field(s, first, fields["alpha"])
    archive_type(s, type_id)
    err = refuses("wf_draft_invalid", wd.publish_draft, s, built.definition_id)
    assert [p.code for p in err.problems] == ["required_field_archived"]
    wt.restore_work_type(s, type_id)
    assert wd.publish_draft(s, built.definition_id) == built.version_id


def test_the_field_itself_being_archived_is_still_reported_as_before(s):
    _type_id, fields = make_work_type(s, "סוג", ("alpha",))
    v, (a, *_rest) = linear(s)
    wd.add_required_field(s, a, fields["alpha"])
    wt.archive_field(s, fields["alpha"])
    problem = wd.validate_draft(s.conn, v)[0]
    assert problem.code == "required_field_archived" and "archived" in problem.detail and "work type" not in problem.detail
    info = wd.describe_version(s.conn, v).stages[0].required_fields[0]
    assert info.archived and not info.work_type_archived and info.unavailable


# ------------------------------------------------------------------------------------------------ ids beyond int64

BIG_IDS = [2**63, 2**70, -(2**63) - 1, -(2**70), 2**63 - 1, 10**30]


@pytest.mark.parametrize("big", BIG_IDS)
def test_ids_beyond_sqlites_range_are_simply_not_found(s, big):
    built = make_linear(s, "מזהים", ("א", "ב"))
    a = next(iter(built.stages.values()))
    before = row_counts(s.conn)
    readers = [
        lambda: wd.get_definition(s.conn, big), lambda: wd.get_version(s.conn, big),
        lambda: wd.list_versions(s.conn, big), lambda: wd.describe_version(s.conn, big),
        lambda: wd.validate_draft(s.conn, big), lambda: wd.diff_versions(s.conn, big, built.version_id),
        lambda: wd.diff_versions(s.conn, built.version_id, big),
    ]
    mutators = [
        lambda: wd.update_definition(s, big, name="x"), lambda: wd.archive_definition(s, big),
        lambda: wd.restore_definition(s, big), lambda: wd.ensure_draft(s, big), lambda: wd.discard_draft(s, big),
        lambda: wd.publish_draft(s, big), lambda: wd.duplicate_definition(s, big, "עותק"),
        lambda: wd.set_draft_notes(s, big, "x"), lambda: wd.add_stage(s, big, "x"), lambda: wd.update_stage(s, big, name="x"),
        lambda: wd.move_stage(s, big, 1), lambda: wd.remove_stage(s, big), lambda: wd.add_transition(s, big, a),
        lambda: wd.add_transition(s, a, big), lambda: wd.update_transition(s, big, label="x"),
        lambda: wd.remove_transition(s, big), lambda: wd.add_gate(s, big, "x"), lambda: wd.update_gate(s, big, name="x"),
        lambda: wd.remove_gate(s, big), lambda: wd.add_deliverable(s, big, "x"), lambda: wd.remove_deliverable(s, big),
        lambda: wd.add_step_template(s, big, "x"), lambda: wd.update_step_template(s, big, name="x"),
        lambda: wd.add_required_field(s, big, 1), lambda: wd.add_required_field(s, a, big),
        lambda: wd.remove_required_field(s, a, big), lambda: wd.set_required_fields(s, a, [big]),
    ]
    for call in readers + mutators:
        with pytest.raises(ValidationError) as err:
            call()
        assert err.value.code == "entity_not_found", err.value.code
    assert wd.latest_published(s.conn, big) is None and wd.draft_version(s.conn, big) is None
    assert row_counts(s.conn) == before and not s.conn.in_transaction


def test_an_overflow_that_is_not_an_id_is_never_disguised_as_not_found(s, monkeypatch):
    def broken(*_args, **_kwargs):
        raise OverflowError("int too large to convert to float")

    v, (a, *_rest) = linear(s)
    monkeypatch.setattr(wd, "_check_limit", broken)
    with pytest.raises(OverflowError):
        wd.add_gate(s, a, "שער")


def test_strip_invisible_and_display_text_helpers():
    assert strip_invisible("a\u200bb\u200f\ufeffc\u3164") == "abc" and strip_invisible("a b\u05b0") == "a b\u05b0"
    assert display_text("ab", 20) == "ab" and display_text("", 20) == ""
    assert display_text("x" * 20, 20) == "x" * 20  # exactly the limit: untouched
    assert display_text("x" * 21, 20) == "x" * 19 + "\u2026" and len(display_text("x" * 10**6, 20)) == 20
    assert display_text("a\nb\u2028c\u202ed\u200f\x00", 20) == "a\ufffdb\ufffdc\ufffdd\ufffd\ufffd"
