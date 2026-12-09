"""Classification services: categories, subjects, tags, priorities, status labels, references and independence."""

from __future__ import annotations

import inspect
import json
import random
import re
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pytest

from researchmanager.core import classification as c
from researchmanager.core import store
from researchmanager.core.constants import STATES
from researchmanager.errors import ReadOnlyWorkspace, ValidationError
from researchmanager.i18n import has_key, t


# ------------------------------------------------------------------------------------------------ helpers


def refuse(code, fn, *args, **kwargs):
    with pytest.raises(ValidationError) as info:
        fn(*args, **kwargs)
    assert info.value.code == code, (info.value.code, args, kwargs)
    return info.value


def audit(conn, kind=None, entity_id=None):
    sql, args = "SELECT * FROM audit_log WHERE 1 = 1", []
    if kind is not None:
        sql += " AND entity_kind = ?"
        args.append(kind)
    if entity_id is not None:
        sql += " AND entity_id = ?"
        args.append(entity_id)
    return conn.execute(sql + " ORDER BY id", args).fetchall()


def ops(conn, kind, entity_id=None):
    return [r["operation"] for r in audit(conn, kind, entity_id)]


def table_count(conn, table):
    return conn.execute("SELECT COUNT(*) FROM " + table).fetchone()[0]


def new_project(session, name="פרויקט", **extra):
    return store.insert(session, "project", {"name": name, "name_norm": store.norm(name), **extra}, kind="project")


def new_task(session, title="משימה", **extra):
    return store.insert(session, "task", {"title": title, "title_norm": store.norm(title), **extra}, kind="task")


def row_dict(conn, table, row_id):
    return dict(conn.execute("SELECT * FROM " + table + " WHERE id = ?", (row_id,)).fetchone())


class Boom(RuntimeError):
    pass


def fail_on_nth_update(monkeypatch, n):
    """Make the n-th ``store.update`` call raise (to prove compound operations leave nothing behind)."""
    real = store.update
    calls = {"n": 0}

    def wrapper(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == n:
            raise Boom
        return real(*args, **kwargs)

    monkeypatch.setattr(store, "update", wrapper)


DUP_VARIANTS = [
    ("Purchasing", "purchasing"),
    ("Stores", "  STORES "),
    ("רכש", "רֶכֶשׁ"),  # niqqud
    ("חומרים", "חומרימ"),  # final mem typed as a medial one
    ("מעבדה   כימית", "מעבדה כימית"),  # whitespace runs
]


# ------------------------------------------------------------------------------------------------ kind adapters


@dataclass(frozen=True)
class Kind:
    key: str
    table: str
    prefix: str
    create: Callable
    update: Callable
    archive: Callable
    restore: Callable
    ids: Callable  # (conn, include_archived) -> [id] in list order
    get: Callable
    has_color: bool = True
    setup: Callable | None = None


def _label_setup(s):
    """Status labels cannot archive the last label of a state: give 'in_progress' a permanent base label."""
    c.create_status_label(s, "תווית בסיס", "in_progress")


KINDS = {
    "category": Kind(
        "category", "category", "category", c.create_category, c.update_category, c.archive_category,
        c.restore_category, lambda conn, inc: [r["id"] for r in c.list_categories(conn, inc)], c.get_category,
    ),
    "tag": Kind(
        "tag", "tag", "tag", c.create_tag, c.update_tag, c.archive_tag, c.restore_tag,
        lambda conn, inc: [r["id"] for r in c.list_tags(conn, inc)], c.get_tag,
    ),
    "priority": Kind(
        "priority", "priority_level", "priority", c.create_priority, c.update_priority, c.archive_priority,
        c.restore_priority, lambda conn, inc: [r["id"] for r in c.list_priorities(conn, inc)], c.get_priority,
    ),
    "status_label": Kind(
        "status_label", "status_label", "status_label",
        lambda s, name, **kw: c.create_status_label(s, name, "in_progress", **kw),
        c.update_status_label, c.archive_status_label, c.restore_status_label,
        lambda conn, inc: [r["id"] for r in c.list_status_labels(conn, inc)], c.get_status_label,
        setup=_label_setup,
    ),
    "subject": Kind(
        "subject", "subject", "subject", lambda s, name, **kw: c.create_subject(s, name, **kw), c.update_subject,
        c.archive_subject, c.restore_subject,
        lambda conn, inc: [n.id for n in c.list_subjects(conn, inc)], c.get_subject, has_color=False,
    ),
}


class Env:
    def __init__(self, kind: Kind, session):
        self.kind, self.s, self.conn = kind, session, session.conn
        if kind.setup:
            kind.setup(session)

    def create(self, name, **kw):
        return self.kind.create(self.s, name, **kw)

    def update(self, row_id, changes):
        return self.kind.update(self.s, row_id, changes)

    def archive(self, row_id):
        return self.kind.archive(self.s, row_id)

    def restore(self, row_id):
        return self.kind.restore(self.s, row_id)

    def ids(self, include_archived=False):
        return self.kind.ids(self.conn, include_archived)

    def get(self, row_id):
        return self.kind.get(self.conn, row_id)

    def count(self):
        return table_count(self.conn, self.kind.table)

    def op(self, verb):
        return f"{self.kind.prefix}_{verb}"

    def ops_of(self, row_id):
        return ops(self.conn, self.kind.table, row_id)


@pytest.fixture(params=sorted(KINDS))
def env(request, bare_session):
    return Env(KINDS[request.param], bare_session)


@pytest.fixture(params=[k for k in sorted(KINDS) if KINDS[k].has_color])
def colored(request, bare_session):
    return Env(KINDS[request.param], bare_session)


# ================================================================================================ all kinds


def test_create_stores_a_clean_name_and_is_audited(env):
    rid = env.create("  נושא   לבדיקה ")
    row = env.get(rid)
    assert row["name"] == "נושא לבדיקה"
    assert row["name_norm"] == store.norm("נושא לבדיקה")
    assert row["uid"] and row["created_at"] and row["updated_at"] and row["archived_at"] is None
    (entry,) = audit(env.conn, env.kind.table, rid)
    assert (entry["operation"], entry["actor_label"]) == (env.op("created"), "בודק")
    assert json.loads(entry["changes_json"])["name"] == [None, "נושא לבדיקה"]
    assert rid in env.ids()


BAD_NAMES = [
    ("", "required"),
    ("   ", "required"),
    (None, "required"),
    ("\u05b0\u05b1", "required"),  # niqqud only: empty once normalised
    ("שם\x00", "invalid_value"),
    ("שם\x1b[0m", "invalid_value"),
    ("א" * 121, "too_long"),
]


def test_bad_names_are_refused_without_side_effects(env):
    before, audited = env.count(), len(audit(env.conn))
    for name, code in BAD_NAMES:
        refuse(code, env.create, name)
    assert env.count() == before and len(audit(env.conn)) == audited


def test_name_length_boundary(env):
    rid = env.create("ב" * c.NAME_MAX)
    assert len(env.get(rid)["name"]) == 120


def test_names_are_unique_across_case_niqqud_final_letters_and_spacing(env):
    for first, second in DUP_VARIANTS:
        env.create(first)
        before = env.count()
        error = refuse("duplicate_name", env.create, second)
        assert error.params["entity"] == env.kind.table
        assert env.count() == before


def test_name_may_be_reused_once_the_other_row_is_archived(env):
    first = env.create("שם משותף")
    env.archive(first)
    second = env.create("שם משותף")
    assert second != first
    assert env.get(first)["name"] == env.get(second)["name"]
    # restoring the old one would now clash
    error = refuse("duplicate_name", env.restore, first)
    assert env.get(first)["archived_at"] is not None
    assert error.user_message() == t("error.duplicate_name")


def test_restore_after_the_clash_is_resolved(env):
    first = env.create("שם משותף")
    env.archive(first)
    second = env.create("שם משותף")
    refuse("duplicate_name", env.restore, first)
    env.update(first, {"name": "שם ישן"})  # an archived row may be renamed to clear the clash
    env.restore(first)
    assert env.get(first)["archived_at"] is None
    assert env.get(first)["name"] == "שם ישן" and env.get(second)["archived_at"] is None


def test_rename_to_a_name_of_another_live_row_is_refused(env):
    env.create("אלפא")
    other = env.create("בטא")
    refuse("duplicate_name", env.update, other, {"name": "אלפא"})
    refuse("duplicate_name", env.update, other, {"name": " אַלְפָא "})
    assert env.get(other)["name"] == "בטא"


def test_rename_to_the_same_name_in_another_spelling_is_fine(env):
    rid = env.create("Alpha")
    assert env.update(rid, {"name": "ALPHA"}) is True
    assert env.get(rid)["name"] == "ALPHA"
    assert env.update(rid, {"name": "ALPHA"}) is False


def test_rename_keeps_the_id_and_uid_and_is_audited(env):
    rid = env.create("ישן")
    uid = env.get(rid)["uid"]
    assert env.update(rid, {"name": "חדש"}) is True
    row = env.get(rid)
    assert (row["name"], row["name_norm"], row["uid"]) == ("חדש", store.norm("חדש"), uid)
    last = audit(env.conn, env.kind.table, rid)[-1]
    assert last["operation"] == env.op("updated")
    changes = json.loads(last["changes_json"])
    assert changes["name"] == ["ישן", "חדש"] and "name_norm" not in changes


def test_update_rejects_unknown_fields_and_bad_values(env):
    rid = env.create("א")
    for key in ("archived_at", "uid", "id", "name_norm", "sort_order", "rank", "parent_id"):
        with pytest.raises(ValueError):
            env.update(rid, {key: 1})
    refuse("required", env.update, rid, {"name": " "})
    refuse("too_long", env.update, rid, {"name": "x" * 121})
    refuse("entity_not_found", env.update, 99999, {"name": "x"})
    assert env.get(rid)["name"] == "א"


def test_noop_update_writes_no_audit_row(env):
    rid = env.create("א")
    before = len(audit(env.conn, env.kind.table, rid))
    assert env.update(rid, {}) is False
    assert env.update(rid, {"name": "א"}) is False
    assert len(audit(env.conn, env.kind.table, rid)) == before


def test_archive_and_restore_keep_the_row_readable(env):
    keep = env.create("נשאר")
    rid = env.create("יוצא")
    env.archive(rid)
    row = env.get(rid)
    assert row["archived_at"] is not None and row["name"] == "יוצא"
    assert rid not in env.ids() and keep in env.ids()
    assert rid in env.ids(include_archived=True)
    env.restore(rid)
    assert env.get(rid)["archived_at"] is None and rid in env.ids()
    assert env.ops_of(rid) == [env.op("created"), env.op("archived"), env.op("restored")]


def test_archive_and_restore_are_idempotent(env):
    rid = env.create("א")
    env.restore(rid)
    env.archive(rid)
    env.archive(rid)
    env.restore(rid)
    env.restore(rid)
    assert env.ops_of(rid) == [env.op("created"), env.op("archived"), env.op("restored")]


def test_archive_restore_unknown_ids(env):
    refuse("entity_not_found", env.archive, 99999)
    refuse("entity_not_found", env.restore, 99999)
    assert env.get(99999) is None


def test_archived_rows_are_listed_last(env):
    if env.kind.table == "subject":
        pytest.skip("subjects keep archived nodes in tree position (see test_subject_tree_keeps_archived_nodes_in_their_place)")
    first = env.create("אאא")
    second = env.create("בבב")
    third = env.create("גגג")
    env.archive(first)
    listed = [i for i in env.ids(include_archived=True) if i in (first, second, third)]
    assert listed[-1] == first and set(listed[:2]) == {second, third}


def test_references_survive_archiving_and_renaming(env):
    """Records keep pointing at an archived row; the name they show follows a rename."""
    rid = env.create("יעד")
    column = {"category": "category_id", "subject": "subject_id", "priority_level": "priority_id",
              "status_label": "status_label_id", "tag": None}[env.kind.table]
    s, conn = env.s, env.conn
    if column:
        project = new_project(s, **{column: rid})
        task = new_task(s, project_id=project, **{column: rid})
    else:
        project, task = new_project(s), new_task(s)
        conn.execute("INSERT INTO project_tag (project_id, tag_id) VALUES (?, ?)", (project, rid))
        conn.execute("INSERT INTO task_tag (task_id, tag_id) VALUES (?, ?)", (task, rid))
    env.archive(rid)
    env.update(rid, {"name": "יעד בשם חדש"})
    if column:
        for table, row_id in (("project", project), ("task", task)):
            assert row_dict(conn, table, row_id)[column] == rid
        joined = conn.execute(
            "SELECT x.name, x.archived_at FROM task t JOIN " + env.kind.table + " x ON x.id = t." + column
            + " WHERE t.id = ?",
            (task,),
        ).fetchone()
    else:
        joined = conn.execute(
            "SELECT x.name, x.archived_at FROM task_tag t JOIN tag x ON x.id = t.tag_id WHERE t.task_id = ?", (task,)
        ).fetchone()
    assert joined["name"] == "יעד בשם חדש" and joined["archived_at"] is not None
    # existing records are untouched, new assignments are refused
    refuse("archived_ref", c.ensure_active, conn, env.kind.table, rid)
    refuse("archived_ref", c.check_assignment, conn, env.kind.table, rid, None)
    c.check_assignment(conn, env.kind.table, rid, rid)  # keeping the current value is always allowed
    c.check_assignment(conn, env.kind.table, None, rid)  # clearing it too
    usage = c.usage_counts(conn, env.kind.table, rid)
    assert usage["projects"] == 1 and usage["tasks"] == 1
    env.restore(rid)
    assert c.ensure_active(conn, env.kind.table, rid)["id"] == rid


# ------------------------------------------------------------------------------------------------ colors


def test_valid_colors_are_stored_lowercase(colored):
    for i, value in enumerate(["#336699", "#ABCDEF", "#abcdef", " #123456 "]):
        rid = colored.create(f"צבעוני {i}", color=value)
        assert colored.get(rid)["color"] == value.strip().lower()
        other = colored.create(f"אחר {i}")
        assert colored.get(other)["color"] is None
        assert colored.update(other, {"color": value}) is True
        assert colored.get(other)["color"] == value.strip().lower()


def test_invalid_colors_are_refused(colored):
    bad = ["336699", "#12345", "#1234567", "#12345g", "red", "rgb(1,2,3)", "# 12345", "#12 456", 0x336699]
    before = colored.count()
    for value in bad:
        refuse("invalid_color", colored.create, "צבעוני", color=value)
    assert colored.count() == before
    rid = colored.create("תקין", color="#112233")
    for value in bad:
        refuse("invalid_color", colored.update, rid, {"color": value})
    assert colored.get(rid)["color"] == "#112233"


def test_color_can_be_cleared(colored):
    for i, empty in enumerate([None, "", "   "]):
        rid = colored.create(f"צבעוני {i}", color="#112233")
        assert colored.update(rid, {"color": empty}) is True
        assert colored.get(rid)["color"] is None


def test_color_change_is_audited(colored):
    rid = colored.create("צבעוני")
    colored.update(rid, {"color": "#FF0000"})
    assert json.loads(audit(colored.conn, colored.kind.table, rid)[-1]["changes_json"]) == {"color": [None, "#ff0000"]}


# ================================================================================================ categories


def cat_names(conn, include_archived=False):
    return [r["name"] for r in c.list_categories(conn, include_archived)]


def test_categories_are_appended_in_creation_order(bare_session):
    s = bare_session
    ids = [c.create_category(s, n) for n in ("ג", "א", "ב")]
    assert [r["id"] for r in c.list_categories(s.conn)] == ids
    assert [r["sort_order"] for r in c.list_categories(s.conn)] == [1, 2, 3]


def test_category_order_ties_break_by_name(bare_session):
    s = bare_session
    for name in ("ת", "א", "ב"):
        c.create_category(s, name)
    s.conn.execute("UPDATE category SET sort_order = 7")  # equal sort_order everywhere
    assert cat_names(s.conn) == ["א", "ב", "ת"]


def test_move_category_up_and_down_with_boundaries(bare_session):
    s = bare_session
    a, b, d = (c.create_category(s, n) for n in ("א", "ב", "ג"))
    assert c.move_category(s, a, c.UP) is False  # already first
    assert c.move_category(s, d, c.DOWN) is False  # already last
    assert c.move_category(s, d, c.UP) is True
    assert [r["id"] for r in c.list_categories(s.conn)] == [a, d, b]
    assert c.move_category(s, a, c.DOWN) is True
    assert [r["id"] for r in c.list_categories(s.conn)] == [d, a, b]
    assert [r["sort_order"] for r in c.list_categories(s.conn)] == [1, 2, 3]
    assert set(ops(s.conn, "category")) == {"category_created", "category_moved"}


def test_move_rejects_bad_direction_and_archived_rows(bare_session):
    s = bare_session
    a = c.create_category(s, "א")
    refuse("invalid_value", c.move_category, s, a, "sideways")
    c.archive_category(s, a)
    refuse("archived_item", c.move_category, s, a, c.UP)
    refuse("entity_not_found", c.move_category, s, 4040, c.UP)


def test_move_normalises_ties_in_sort_order(bare_session):
    s = bare_session
    a, b, d = (c.create_category(s, n) for n in ("א", "ב", "ג"))
    s.conn.execute("UPDATE category SET sort_order = 0")  # as left by data written without an order
    assert c.move_category(s, d, c.UP) is True
    assert [r["id"] for r in c.list_categories(s.conn)] == [a, d, b]
    assert [r["sort_order"] for r in c.list_categories(s.conn)] == [1, 2, 3]


def test_reorder_categories_sets_the_whole_order(bare_session):
    s = bare_session
    a, b, d = (c.create_category(s, n) for n in ("א", "ב", "ג"))
    c.reorder_categories(s, [d, a, b])
    assert [r["id"] for r in c.list_categories(s.conn)] == [d, a, b]
    before = len(audit(s.conn, "category"))
    c.reorder_categories(s, [d, a, b])  # nothing changes -> nothing audited
    assert len(audit(s.conn, "category")) == before


def test_reorder_ignores_archived_rows_and_requires_exactly_the_active_set(bare_session):
    s = bare_session
    a, b, d = (c.create_category(s, n) for n in ("א", "ב", "ג"))
    c.archive_category(s, b)
    c.reorder_categories(s, [d, a])
    assert [r["id"] for r in c.list_categories(s.conn)] == [d, a]
    for bad in ([a], [a, d, b], [a, a, d], [a, d, 999], []):
        refuse("invalid_value", c.reorder_categories, s, bad)
    assert [r["id"] for r in c.list_categories(s.conn)] == [d, a]


def test_failed_reorder_is_all_or_nothing(bare_session, monkeypatch):
    s = bare_session
    ids = [c.create_category(s, n) for n in "אבגד"]
    audited = len(audit(s.conn))
    fail_on_nth_update(monkeypatch, 2)
    with pytest.raises(Boom):
        c.reorder_categories(s, list(reversed(ids)))
    monkeypatch.undo()
    assert [r["id"] for r in c.list_categories(s.conn)] == ids
    assert [r["sort_order"] for r in c.list_categories(s.conn)] == [1, 2, 3, 4]
    assert len(audit(s.conn)) == audited and not s.conn.in_transaction


def test_new_category_goes_after_archived_ones_too(bare_session):
    s = bare_session
    a, b = c.create_category(s, "א"), c.create_category(s, "ב")
    c.archive_category(s, b)
    d = c.create_category(s, "ג")
    assert s.conn.execute("SELECT sort_order FROM category WHERE id = ?", (d,)).fetchone()[0] == 3
    assert [r["id"] for r in c.list_categories(s.conn)] == [a, d]


# ================================================================================================ tags


def test_tags_are_ordered_by_name(bare_session):
    s = bare_session
    ids = {n: c.create_tag(s, n) for n in ("תגית ג", "תגית א", "תגית ב")}
    assert [r["name"] for r in c.list_tags(s.conn)] == ["תגית א", "תגית ב", "תגית ג"]
    c.archive_tag(s, ids["תגית א"])
    assert [r["name"] for r in c.list_tags(s.conn)] == ["תגית ב", "תגית ג"]
    assert [r["name"] for r in c.list_tags(s.conn, include_archived=True)] == ["תגית ב", "תגית ג", "תגית א"]


def test_tag_assignments_survive_archiving(bare_session):
    s = bare_session
    tag = c.create_tag(s, "דחוף")
    project, task = new_project(s), new_task(s)
    s.conn.execute("INSERT INTO project_tag (project_id, tag_id) VALUES (?, ?)", (project, tag))
    s.conn.execute("INSERT INTO task_tag (task_id, tag_id) VALUES (?, ?)", (task, tag))
    c.archive_tag(s, tag)
    assert c.usage_counts(s.conn, "tag", tag) == {"projects": 1, "tasks": 1}
    refuse("archived_ref", c.ensure_active, s.conn, "tag", tag)


# ================================================================================================ subjects


def build_tree(s):
    """כימיה > (אורגנית > סינתזה, אנליטית) ; פיזיקה"""
    chem = c.create_subject(s, "כימיה")
    phys = c.create_subject(s, "פיזיקה")
    org = c.create_subject(s, "אורגנית", parent_id=chem)
    ana = c.create_subject(s, "אנליטית", parent_id=chem)
    syn = c.create_subject(s, "סינתזה", parent_id=org)
    return {"chem": chem, "phys": phys, "org": org, "ana": ana, "syn": syn}


def test_subject_tree_structure_and_order(bare_session):
    s = bare_session
    n = build_tree(s)
    roots = c.subject_tree(s.conn)
    assert [r.name for r in roots] == ["כימיה", "פיזיקה"]
    chem = roots[0]
    assert [k.name for k in chem.children] == ["אורגנית", "אנליטית"]  # creation order (sort_order)
    syn = chem.children[0].children[0]
    assert (syn.id, syn.depth, syn.path, syn.children) == (n["syn"], 3, ("כימיה", "אורגנית", "סינתזה"), ())
    assert roots[1].children == () and roots[1].depth == 1 and roots[1].parent_id is None
    assert chem.children[0].parent_id == n["chem"] and not chem.archived and chem.uid


def test_subject_order_ties_break_by_name(bare_session):
    s = bare_session
    n = build_tree(s)
    s.conn.execute("UPDATE subject SET sort_order = 0")
    roots = c.subject_tree(s.conn)
    assert [r.name for r in roots] == sorted(["כימיה", "פיזיקה"], key=store.norm)
    chem = next(r for r in roots if r.id == n["chem"])
    assert [k.name for k in chem.children] == sorted(["אורגנית", "אנליטית"], key=store.norm)


def test_subject_tree_keeps_archived_nodes_in_their_place(bare_session):
    s = bare_session
    n = build_tree(s)
    c.archive_subject(s, n["chem"])
    assert [x.name for x in c.list_subjects(s.conn, include_archived=True)] == [
        "כימיה", "אורגנית", "סינתזה", "אנליטית", "פיזיקה"
    ]
    assert [x.archived for x in c.list_subjects(s.conn, include_archived=True)] == [True, True, True, True, False]
    assert [x.name for x in c.list_subjects(s.conn)] == ["פיזיקה"]


def test_list_subjects_is_depth_first(bare_session):
    s = bare_session
    build_tree(s)
    assert [(x.name, x.depth) for x in c.list_subjects(s.conn)] == [
        ("כימיה", 1), ("אורגנית", 2), ("סינתזה", 3), ("אנליטית", 2), ("פיזיקה", 1),
    ]


def test_subject_paths(bare_session):
    s = bare_session
    n = build_tree(s)
    assert c.subject_path(s.conn, n["syn"]) == ("כימיה", "אורגנית", "סינתזה")
    assert c.subject_path(s.conn, n["chem"]) == ("כימיה",)
    assert c.subject_depth(s.conn, n["syn"]) == 3 and c.subject_depth(s.conn, n["phys"]) == 1
    assert c.subject_path_text(s.conn, n["syn"]) == "כימיה" + c.PATH_SEPARATOR + "אורגנית" + c.PATH_SEPARATOR + "סינתזה"
    refuse("entity_not_found", c.subject_path, s.conn, 12345)
    refuse("entity_not_found", c.subject_path_text, s.conn, 12345)


def test_subject_names_are_unique_among_siblings_only(bare_session):
    s = bare_session
    n = build_tree(s)
    refuse("duplicate_name", c.create_subject, s, "כִּימְיָה")  # root level clash (niqqud)
    refuse("duplicate_name", c.create_subject, s, "אנליטית", parent_id=n["chem"])
    # the same name under another parent (or at the root) is a different subject
    other = c.create_subject(s, "אנליטית", parent_id=n["phys"])
    root_level = c.create_subject(s, "אנליטית")
    assert len({other, root_level, n["ana"]}) == 3
    refuse("duplicate_name", c.update_subject, s, n["org"], {"name": "אנליטית"})


def test_subject_parent_must_exist_and_be_active(bare_session):
    s = bare_session
    n = build_tree(s)
    refuse("entity_not_found", c.create_subject, s, "x", parent_id=9999)
    c.archive_subject(s, n["phys"])
    refuse("archived_ref", c.create_subject, s, "x", parent_id=n["phys"])


def test_reparent_moves_the_subtree_and_appends_after_new_siblings(bare_session):
    s = bare_session
    n = build_tree(s)
    assert c.reparent_subject(s, n["org"], n["phys"]) is True
    assert c.subject_path(s.conn, n["syn"]) == ("פיזיקה", "אורגנית", "סינתזה")
    roots = c.subject_tree(s.conn)
    assert [k.name for k in roots[0].children] == ["אנליטית"]
    assert [k.name for k in roots[1].children] == ["אורגנית"]
    assert c.reparent_subject(s, n["ana"], n["phys"]) is True
    assert [k.name for k in c.subject_tree(s.conn)[1].children] == ["אורגנית", "אנליטית"]
    assert ops(s.conn, "subject", n["org"])[-1] == "subject_reparented"


def test_reparent_to_root_and_noop(bare_session):
    s = bare_session
    n = build_tree(s)
    assert c.reparent_subject(s, n["org"], None) is True
    assert c.subject_path(s.conn, n["syn"]) == ("אורגנית", "סינתזה")
    before = len(audit(s.conn, "subject"))
    assert c.reparent_subject(s, n["org"], None) is False
    assert c.reparent_subject(s, n["ana"], n["chem"]) is False
    assert len(audit(s.conn, "subject")) == before


def test_reparent_refuses_cycles(bare_session):
    s = bare_session
    n = build_tree(s)
    refuse("cycle", c.reparent_subject, s, n["chem"], n["chem"])  # itself
    refuse("cycle", c.reparent_subject, s, n["chem"], n["org"])  # child
    refuse("cycle", c.reparent_subject, s, n["chem"], n["syn"])  # grandchild
    refuse("cycle", c.reparent_subject, s, n["org"], n["syn"])
    assert c.subject_path(s.conn, n["syn"]) == ("כימיה", "אורגנית", "סינתזה")
    assert c.reparent_subject(s, n["syn"], n["chem"]) is True  # a harmless move still works


def test_reparent_refuses_unknown_or_archived_targets_and_sibling_clashes(bare_session):
    s = bare_session
    n = build_tree(s)
    refuse("entity_not_found", c.reparent_subject, s, n["org"], 9999)
    refuse("entity_not_found", c.reparent_subject, s, 9999, n["phys"])
    other = c.create_subject(s, "אורגנית", parent_id=n["phys"])
    refuse("duplicate_name", c.reparent_subject, s, n["org"], n["phys"])
    c.archive_subject(s, other)
    assert c.reparent_subject(s, n["org"], n["phys"]) is True  # the clashing twin is archived: fine
    c.archive_subject(s, n["chem"])
    refuse("archived_ref", c.reparent_subject, s, n["phys"], n["chem"])


def test_db_trigger_also_rejects_cycles(bare_session):
    s = bare_session
    n = build_tree(s)
    with pytest.raises(sqlite3.IntegrityError, match="subject_cycle"):
        s.conn.execute("UPDATE subject SET parent_id = ? WHERE id = ?", (n["syn"], n["chem"]))
    with pytest.raises(sqlite3.IntegrityError, match="subject_cycle"):
        s.conn.execute("UPDATE subject SET parent_id = id WHERE id = ?", (n["chem"],))


def test_db_unique_index_rejects_sibling_clashes(bare_session):
    s = bare_session
    n = build_tree(s)
    now = store.now()
    with pytest.raises(sqlite3.IntegrityError):
        s.conn.execute(
            "INSERT INTO subject (uid, parent_id, name, name_norm, created_at, updated_at) VALUES ('u', ?, 'x', ?, ?, ?)",
            (n["chem"], store.norm("אנליטית"), now, now),
        )


def test_dberrors_that_slip_past_the_prechecks_are_translated(bare_session, monkeypatch):
    s = bare_session
    n = build_tree(s)
    monkeypatch.setattr(c, "_ensure_unique", lambda *a, **k: None)
    refuse("duplicate_name", c.create_subject, s, "אנליטית", parent_id=n["chem"])
    monkeypatch.undo()
    monkeypatch.setattr(c, "_IN_CHAIN_SQL", "SELECT 1 WHERE ? = ? AND 0")
    error = refuse("cycle", c.reparent_subject, s, n["chem"], n["syn"])
    assert isinstance(error.__cause__, sqlite3.IntegrityError)
    assert c.subject_path(s.conn, n["syn"]) == ("כימיה", "אורגנית", "סינתזה")
    assert not s.conn.in_transaction


def chain(s, length, parent_id=None, prefix="רמה"):
    ids = []
    for i in range(length):
        parent_id = c.create_subject(s, f"{prefix} {i + 1}", parent_id=parent_id)
        ids.append(parent_id)
    return ids


def test_depth_limit_on_create(bare_session):
    s = bare_session
    ids = chain(s, c.MAX_SUBJECT_DEPTH)  # exactly at the limit is fine
    assert c.subject_depth(s.conn, ids[-1]) == c.MAX_SUBJECT_DEPTH
    error = refuse("subject_too_deep", c.create_subject, s, "עמוק מדי", parent_id=ids[-1])
    assert error.params["limit"] == c.MAX_SUBJECT_DEPTH and str(c.MAX_SUBJECT_DEPTH) in error.user_message()
    assert table_count(s.conn, "subject") == c.MAX_SUBJECT_DEPTH


def test_depth_limit_on_reparent_counts_the_whole_moved_subtree(bare_session):
    s = bare_session
    target = chain(s, 3, prefix="יעד")  # depth 1..3
    moving = chain(s, 3, prefix="נע")  # a 3-level subtree
    assert c.reparent_subject(s, moving[0], target[-1]) is True  # 3 + 3 = 6: allowed
    c.reparent_subject(s, moving[0], None)
    deeper = c.create_subject(s, "מתחת ליעד", parent_id=target[-1])  # target chain now 4 levels
    refuse("subject_too_deep", c.reparent_subject, s, moving[0], deeper)  # 4 + 3 = 7
    assert c.subject_path(s.conn, moving[-1])[0] == "נע 1"  # unchanged
    leaf = moving[-1]  # a single level may still go deep
    assert c.reparent_subject(s, leaf, deeper) is True  # 4 + 1 = 5


def test_archive_subject_archives_the_whole_active_subtree_once(bare_session):
    s = bare_session
    n = build_tree(s)
    c.archive_subject(s, n["org"])  # org + syn
    assert c.get_subject(s.conn, n["syn"])["archived_at"] is not None
    assert c.get_subject(s.conn, n["ana"])["archived_at"] is None
    c.archive_subject(s, n["chem"])  # chem + ana; org/syn are already archived
    for key in ("chem", "org", "ana", "syn"):
        assert c.get_subject(s.conn, n[key])["archived_at"] is not None
    assert c.get_subject(s.conn, n["phys"])["archived_at"] is None
    for key in ("chem", "org", "ana", "syn"):
        assert ops(s.conn, "subject", n[key]).count("subject_archived") == 1  # no double audit
    assert [r.name for r in c.subject_tree(s.conn)] == ["פיזיקה"]
    full = c.subject_tree(s.conn, include_archived=True)
    assert [r.name for r in full] == ["כימיה", "פיזיקה"] and full[0].archived and full[0].children[0].archived
    assert [x.name for x in c.list_subjects(s.conn, include_archived=True)][0] == "כימיה"


def test_archiving_a_subject_rolls_back_completely_on_failure(bare_session, monkeypatch):
    s = bare_session
    n = build_tree(s)
    audited = len(audit(s.conn, "subject"))
    fail_on_nth_update(monkeypatch, 2)
    with pytest.raises(Boom):
        c.archive_subject(s, n["chem"])
    monkeypatch.undo()
    assert all(r["archived_at"] is None for r in s.conn.execute("SELECT archived_at FROM subject"))
    assert len(audit(s.conn, "subject")) == audited


def test_restore_subject_needs_a_live_parent_and_restores_only_itself(bare_session):
    s = bare_session
    n = build_tree(s)
    c.archive_subject(s, n["chem"])
    refuse("archived_ref", c.restore_subject, s, n["org"])  # parent still archived
    c.restore_subject(s, n["chem"])
    assert c.get_subject(s.conn, n["org"])["archived_at"] is not None  # children stay archived
    c.restore_subject(s, n["org"])
    assert [k.name for k in c.subject_tree(s.conn)[0].children] == ["אורגנית"]
    c.restore_subject(s, n["syn"])
    assert c.subject_path(s.conn, n["syn"]) == ("כימיה", "אורגנית", "סינתזה")


def test_restore_subject_refuses_a_sibling_name_clash(bare_session):
    s = bare_session
    n = build_tree(s)
    c.archive_subject(s, n["ana"])
    c.create_subject(s, "אנליטית", parent_id=n["chem"])
    refuse("duplicate_name", c.restore_subject, s, n["ana"])
    c.update_subject(s, n["ana"], {"name": "אנליטית ישנה"})
    c.restore_subject(s, n["ana"])
    assert c.get_subject(s.conn, n["ana"])["archived_at"] is None


def test_archived_subject_can_be_moved_to_a_live_parent_and_restored_there(bare_session):
    s = bare_session
    n = build_tree(s)
    c.archive_subject(s, n["chem"])
    assert c.reparent_subject(s, n["org"], n["phys"]) is True  # rescue the archived branch
    c.restore_subject(s, n["org"])
    assert c.subject_path(s.conn, n["syn"]) == ("פיזיקה", "אורגנית", "סינתזה")


def test_move_subject_among_siblings(bare_session):
    s = bare_session
    n = build_tree(s)
    assert c.move_subject(s, n["org"], c.UP) is False
    assert c.move_subject(s, n["ana"], c.DOWN) is False
    assert c.move_subject(s, n["ana"], c.UP) is True
    assert [k.name for k in c.subject_tree(s.conn)[0].children] == ["אנליטית", "אורגנית"]
    assert [r.name for r in c.subject_tree(s.conn)] == ["כימיה", "פיזיקה"]  # other levels untouched
    assert c.move_subject(s, n["phys"], c.UP) is True
    assert [r.name for r in c.subject_tree(s.conn)] == ["פיזיקה", "כימיה"]
    c.archive_subject(s, n["org"])
    refuse("archived_item", c.move_subject, s, n["org"], c.UP)
    refuse("invalid_value", c.move_subject, s, n["ana"], "left")


def test_reorder_subjects_per_parent(bare_session):
    s = bare_session
    n = build_tree(s)
    c.reorder_subjects(s, n["chem"], [n["ana"], n["org"]])
    assert [k.name for k in c.subject_tree(s.conn)[0].children] == ["אנליטית", "אורגנית"]
    c.reorder_subjects(s, None, [n["phys"], n["chem"]])
    assert [r.name for r in c.subject_tree(s.conn)] == ["פיזיקה", "כימיה"]
    refuse("invalid_value", c.reorder_subjects, s, n["chem"], [n["ana"]])
    refuse("invalid_value", c.reorder_subjects, s, n["chem"], [n["ana"], n["phys"]])  # not children of chem
    refuse("invalid_value", c.reorder_subjects, s, None, [n["chem"]])  # roots are two
    refuse("entity_not_found", c.reorder_subjects, s, 4321, [])


# ================================================================================================ priorities


def ranks(conn):
    return [(r["name"], r["rank"]) for r in c.list_priorities(conn)]


def assert_contiguous(conn):
    active = c.list_priorities(conn)
    assert [r["rank"] for r in active] == list(range(1, len(active) + 1)), ranks(conn)
    assert len({r["name_norm"] for r in active}) == len(active)


def prios(s, *names):
    return [c.create_priority(s, n) for n in names]


def test_priorities_are_ranked_most_urgent_first(bare_session):
    s = bare_session
    a, b, d = prios(s, "דחוף", "גבוה", "רגיל")
    assert ranks(s.conn) == [("דחוף", 1), ("גבוה", 2), ("רגיל", 3)]
    assert c.get_priority(s.conn, a)["rank"] == 1  # the most urgent is rank 1
    assert (b, d) == (a + 1, a + 2)


def test_create_priority_at_a_rank_shifts_the_others(bare_session):
    s = bare_session
    prios(s, "ב", "ג")
    c.create_priority(s, "א", rank=1)
    assert ranks(s.conn) == [("א", 1), ("ב", 2), ("ג", 3)]
    c.create_priority(s, "ב2", rank=3)
    assert ranks(s.conn) == [("א", 1), ("ב", 2), ("ב2", 3), ("ג", 4)]
    c.create_priority(s, "סוף", rank=5)
    assert ranks(s.conn)[-1] == ("סוף", 5)
    assert_contiguous(s.conn)


def test_create_priority_rejects_out_of_range_ranks(bare_session):
    s = bare_session
    prios(s, "א", "ב")
    for bad in [0, -1, 4, 99, True, "1", 1.0]:  # valid ranks are 1..3
        refuse("invalid_value", c.create_priority, s, "ג", rank=bad)
    assert ranks(s.conn) == [("א", 1), ("ב", 2)]


def test_create_priority_rank_on_an_empty_list(bare_session):
    s = bare_session
    refuse("invalid_value", c.create_priority, s, "א", rank=2)
    c.create_priority(s, "א", rank=1)
    assert ranks(s.conn) == [("א", 1)]


def test_move_priority_up_and_down_keeps_ranks_contiguous(bare_session):
    s = bare_session
    a, b, d = prios(s, "א", "ב", "ג")
    assert c.move_priority(s, a, c.UP) is False  # already the most urgent
    assert c.move_priority(s, d, c.DOWN) is False  # already the least urgent
    assert c.move_priority(s, d, c.UP) is True
    assert ranks(s.conn) == [("א", 1), ("ג", 2), ("ב", 3)]
    assert c.move_priority(s, a, c.DOWN) is True
    assert ranks(s.conn) == [("ג", 1), ("א", 2), ("ב", 3)]
    assert_contiguous(s.conn)
    refuse("invalid_value", c.move_priority, s, a, "x")
    refuse("entity_not_found", c.move_priority, s, 999, c.UP)
    c.archive_priority(s, b)
    refuse("archived_item", c.move_priority, s, b, c.UP)


def test_reorder_priorities(bare_session):
    s = bare_session
    a, b, d = prios(s, "א", "ב", "ג")
    c.reorder_priorities(s, [d, a, b])
    assert ranks(s.conn) == [("ג", 1), ("א", 2), ("ב", 3)]
    for bad in ([a, b], [a, b, d, d], [a, b, 77], []):
        refuse("invalid_value", c.reorder_priorities, s, bad)
    assert ranks(s.conn) == [("ג", 1), ("א", 2), ("ב", 3)]


def test_archiving_a_priority_closes_the_gap(bare_session):
    s = bare_session
    a, b, d = prios(s, "א", "ב", "ג")
    c.archive_priority(s, b)
    assert ranks(s.conn) == [("א", 1), ("ג", 2)]
    assert [(r["name"]) for r in c.list_priorities(s.conn, include_archived=True)] == ["א", "ג", "ב"]
    c.archive_priority(s, a)
    assert ranks(s.conn) == [("ג", 1)]
    c.archive_priority(s, d)  # nothing active left is fine for priorities
    assert ranks(s.conn) == []
    c.archive_priority(s, d)  # idempotent


def test_restoring_a_priority_returns_it_to_its_old_rank(bare_session):
    s = bare_session
    a, b, d, e = prios(s, "א", "ב", "ג", "ד")
    c.archive_priority(s, b)
    assert ranks(s.conn) == [("א", 1), ("ג", 2), ("ד", 3)]
    c.restore_priority(s, b)
    assert ranks(s.conn) == [("א", 1), ("ב", 2), ("ג", 3), ("ד", 4)]
    c.archive_priority(s, a)  # rank 1
    c.restore_priority(s, a)
    assert ranks(s.conn) == [("א", 1), ("ב", 2), ("ג", 3), ("ד", 4)]
    assert e == c.list_priorities(s.conn)[-1]["id"]


def test_restoring_a_priority_clamps_to_the_end(bare_session):
    s = bare_session
    a, b, d = prios(s, "א", "ב", "ג")
    c.archive_priority(s, d)  # remembers rank 3
    c.archive_priority(s, b)
    c.archive_priority(s, a)
    c.restore_priority(s, d)  # only itself is active: rank 3 clamps to 1
    assert ranks(s.conn) == [("ג", 1)]
    c.restore_priority(s, a)  # old rank 1
    assert ranks(s.conn) == [("א", 1), ("ג", 2)]
    assert_contiguous(s.conn)


def test_priority_name_must_be_free_on_restore(bare_session):
    s = bare_session
    a = c.create_priority(s, "דחוף")
    c.archive_priority(s, a)
    c.create_priority(s, "דחוף")
    refuse("duplicate_name", c.restore_priority, s, a)
    assert c.get_priority(s.conn, a)["archived_at"] is not None
    assert_contiguous(s.conn)


def test_archived_priority_does_not_block_rank_invariants_of_new_ones(bare_session):
    s = bare_session
    a, b = prios(s, "א", "ב")
    c.archive_priority(s, a)
    new = c.create_priority(s, "חדש", rank=1)
    assert ranks(s.conn) == [("חדש", 1), ("ב", 2)]
    assert c.get_priority(s.conn, new)["rank"] == 1


def test_priority_rank_check_constraint_in_the_database(bare_session):
    s = bare_session
    (a,) = prios(s, "א")
    with pytest.raises(sqlite3.IntegrityError):
        s.conn.execute("UPDATE priority_level SET rank = 0 WHERE id = ?", (a,))


def test_random_priority_operations_keep_every_invariant(bare_session):
    s = bare_session
    rng = random.Random(20261209)
    names = iter(f"עדיפות {i}" for i in range(500))
    known: list[int] = []
    for _ in range(140):
        active = [r["id"] for r in c.list_priorities(s.conn)]
        archived = [i for i in known if i not in active]
        action = rng.choice(["create", "create_at", "up", "down", "archive", "restore", "reorder", "rename"])
        if action == "create" or (action in ("up", "down", "archive", "reorder", "rename", "create_at") and not active):
            known.append(c.create_priority(s, next(names)))
        elif action == "create_at":
            known.append(c.create_priority(s, next(names), rank=rng.randint(1, len(active) + 1)))
        elif action in ("up", "down"):
            c.move_priority(s, rng.choice(active), c.UP if action == "up" else c.DOWN)
        elif action == "archive":
            c.archive_priority(s, rng.choice(active))
        elif action == "restore" and archived:
            c.restore_priority(s, rng.choice(archived))
        elif action == "reorder":
            shuffled = active[:]
            rng.shuffle(shuffled)
            c.reorder_priorities(s, shuffled)
            assert [r["id"] for r in c.list_priorities(s.conn)] == shuffled
        elif action == "rename":
            c.update_priority(s, rng.choice(active), {"name": next(names)})
        assert_contiguous(s.conn)


# ================================================================================================ status labels


def label_states(conn):
    """{state: [(name, is_default)]} of the active labels in list order."""
    out: dict[str, list[tuple[str, int]]] = {}
    for r in c.list_status_labels(conn):
        out.setdefault(r["semantic"], []).append((r["name"], r["is_default"]))
    return out


def assert_default_invariant(conn):
    for state, labels in label_states(conn).items():
        assert sum(d for _, d in labels) == 1, (state, labels)
        default = c.default_status_label(conn, state)
        assert default is not None and default["semantic"] == state and default["archived_at"] is None


def test_the_first_label_of_a_state_becomes_its_default(bare_session):
    s = bare_session
    first = c.create_status_label(s, "בעבודה", "in_progress")
    second = c.create_status_label(s, "בפיתוח", "in_progress")
    assert c.get_status_label(s.conn, first)["is_default"] == 1
    assert c.get_status_label(s.conn, second)["is_default"] == 0
    assert c.default_status_label(s.conn, "in_progress")["id"] == first
    assert c.default_status_label(s.conn, "blocked") is None  # no label for that state yet
    other = c.create_status_label(s, "חסום", "blocked")
    assert c.default_status_label(s.conn, "blocked")["id"] == other
    assert_default_invariant(s.conn)


def test_every_execution_state_can_have_labels(bare_session):
    s = bare_session
    for state in STATES:
        rid = c.create_status_label(s, f"תווית {state}", state, color="#abcdef")
        row = c.get_status_label(s.conn, rid)
        assert (row["semantic"], row["is_default"], row["color"]) == (state, 1, "#abcdef")
        assert row["sort_order"] >= 1 and row["name_norm"] == store.norm(f"תווית {state}")
        assert has_key(f"classification.state.{state}")


def test_unknown_semantics_are_refused(bare_session):
    for bad in ["", "done", "archived", "NOT_STARTED", None, "in progress", 3]:
        refuse("invalid_value", c.create_status_label, bare_session, "x", bad)
    assert table_count(bare_session.conn, "status_label") == 0


def test_creating_an_explicit_default_replaces_the_old_one(bare_session):
    s = bare_session
    first = c.create_status_label(s, "א", "waiting")
    second = c.create_status_label(s, "ב", "waiting", is_default=True)
    assert c.get_status_label(s.conn, first)["is_default"] == 0
    assert c.get_status_label(s.conn, second)["is_default"] == 1
    assert ops(s.conn, "status_label", first) == ["status_label_created", "status_label_default_changed"]
    assert_default_invariant(s.conn)


def test_set_default_status_label(bare_session):
    s = bare_session
    a = c.create_status_label(s, "א", "blocked")
    b = c.create_status_label(s, "ב", "blocked")
    other = c.create_status_label(s, "ג", "on_hold")
    assert c.set_default_status_label(s, a) is False  # already the default
    assert c.set_default_status_label(s, b) is True
    assert c.default_status_label(s.conn, "blocked")["id"] == b
    assert c.default_status_label(s.conn, "on_hold")["id"] == other  # other states untouched
    assert_default_invariant(s.conn)
    c.archive_status_label(s, a)
    refuse("archived_ref", c.set_default_status_label, s, a)
    refuse("entity_not_found", c.set_default_status_label, s, 9999)


def test_archiving_the_default_promotes_the_next_label_of_that_state(bare_session):
    s = bare_session
    a = c.create_status_label(s, "א", "in_progress")
    b = c.create_status_label(s, "ב", "in_progress")
    d = c.create_status_label(s, "ג", "in_progress")
    c.move_status_label(s, d, c.UP)  # order now: a, d, b
    c.archive_status_label(s, a)
    assert c.default_status_label(s.conn, "in_progress")["id"] == d  # first in (sort_order, name_norm, id)
    assert c.get_status_label(s.conn, a)["is_default"] == 0 and c.get_status_label(s.conn, b)["is_default"] == 0
    assert_default_invariant(s.conn)
    assert "status_label_default_changed" in ops(s.conn, "status_label", d)


def test_promotion_ties_break_by_name(bare_session):
    s = bare_session
    a = c.create_status_label(s, "ראשון", "in_progress")
    c.create_status_label(s, "תכלת", "in_progress")
    early = c.create_status_label(s, "אבגד", "in_progress")
    s.conn.execute("UPDATE status_label SET sort_order = 0")
    c.archive_status_label(s, a)
    assert c.default_status_label(s.conn, "in_progress")["id"] == early


def test_archiving_a_non_default_label_keeps_the_default(bare_session):
    s = bare_session
    a = c.create_status_label(s, "א", "waiting")
    b = c.create_status_label(s, "ב", "waiting")
    c.archive_status_label(s, b)
    assert c.default_status_label(s.conn, "waiting")["id"] == a
    assert ops(s.conn, "status_label", a) == ["status_label_created"]


def test_the_only_label_of_a_state_cannot_be_archived(bare_session):
    s = bare_session
    only = c.create_status_label(s, "חסום", "blocked")
    audited = len(audit(s.conn, "status_label"))
    error = refuse("state_needs_label", c.archive_status_label, s, only)
    assert error.params["state"] == "blocked"
    assert t("classification.state.blocked") in error.user_message()
    assert c.get_status_label(s.conn, only)["archived_at"] is None
    assert c.default_status_label(s.conn, "blocked")["id"] == only
    assert len(audit(s.conn, "status_label")) == audited
    # a second label makes archiving possible, a third archive is then refused again
    second = c.create_status_label(s, "תקוע", "blocked")
    c.archive_status_label(s, only)
    assert c.default_status_label(s.conn, "blocked")["id"] == second
    refuse("state_needs_label", c.archive_status_label, s, second)
    assert_default_invariant(s.conn)


def test_archiving_an_already_archived_label_is_a_noop_even_for_the_last_state_label(bare_session):
    s = bare_session
    a = c.create_status_label(s, "א", "blocked")
    b = c.create_status_label(s, "ב", "blocked")
    c.archive_status_label(s, a)
    c.archive_status_label(s, a)
    assert c.default_status_label(s.conn, "blocked")["id"] == b


def test_restoring_a_label_does_not_steal_the_default(bare_session):
    s = bare_session
    a = c.create_status_label(s, "א", "blocked")
    b = c.create_status_label(s, "ב", "blocked")
    c.archive_status_label(s, a)
    c.restore_status_label(s, a)
    assert c.get_status_label(s.conn, a)["is_default"] == 0
    assert c.default_status_label(s.conn, "blocked")["id"] == b
    assert_default_invariant(s.conn)


def test_restoring_a_label_takes_the_default_when_its_state_has_none(bare_session):
    s = bare_session
    a = c.create_status_label(s, "א", "blocked")
    b = c.create_status_label(s, "ב", "blocked")
    c.archive_status_label(s, a)
    s.conn.execute("UPDATE status_label SET is_default = 0 WHERE id = ?", (b,))  # a state left without a default
    c.restore_status_label(s, a)
    assert c.default_status_label(s.conn, "blocked")["id"] == a


def test_archiving_repairs_a_state_that_had_no_default(bare_session):
    s = bare_session
    x = c.create_status_label(s, "א", "blocked")
    y = c.create_status_label(s, "ב", "blocked")
    z = c.create_status_label(s, "ג", "blocked")
    s.conn.execute("UPDATE status_label SET is_default = 0")
    c.archive_status_label(s, z)
    assert c.default_status_label(s.conn, "blocked")["id"] == x
    assert y != x


def test_restore_status_label_name_clash_and_unknown(bare_session):
    s = bare_session
    a = c.create_status_label(s, "א", "blocked")
    c.create_status_label(s, "ב", "blocked")
    c.archive_status_label(s, a)
    c.create_status_label(s, "א", "waiting")
    refuse("duplicate_name", c.restore_status_label, s, a)
    refuse("entity_not_found", c.restore_status_label, s, 9999)


def test_status_label_names_are_unique_across_states(bare_session):
    s = bare_session
    c.create_status_label(s, "ממתין", "waiting")
    refuse("duplicate_name", c.create_status_label, s, "מְמַתִּין", "blocked")


def test_a_labels_execution_state_is_locked(bare_session):
    s = bare_session
    a = c.create_status_label(s, "א", "blocked")
    for state in ("waiting", "blocked", "nonsense"):
        refuse("semantic_locked", c.update_status_label, s, a, {"semantic": state})
    refuse("semantic_locked", c.update_status_label, s, a, {"name": "ב", "semantic": "blocked"})
    row = c.get_status_label(s.conn, a)
    assert (row["semantic"], row["name"]) == ("blocked", "א")
    assert c.update_status_label(s, a, {"name": "תקוע", "color": "#112233"}) is True
    assert has_key("error.semantic_locked")


def test_database_enforces_one_default_per_state_and_valid_states(bare_session):
    s = bare_session
    a = c.create_status_label(s, "א", "blocked")
    b = c.create_status_label(s, "ב", "blocked")
    with pytest.raises(sqlite3.IntegrityError):
        s.conn.execute("UPDATE status_label SET is_default = 1 WHERE id = ?", (b,))
    with pytest.raises(sqlite3.IntegrityError):
        s.conn.execute("UPDATE status_label SET semantic = 'archived' WHERE id = ?", (a,))
    # an archived label may keep the flag without clashing (partial index)
    c.archive_status_label(s, a)
    s.conn.execute("UPDATE status_label SET is_default = 1 WHERE id = ?", (a,))


def test_move_status_label_only_swaps_within_the_same_state(bare_session):
    s = bare_session
    a1 = c.create_status_label(s, "א1", "in_progress")
    b1 = c.create_status_label(s, "ב1", "blocked")
    a2 = c.create_status_label(s, "א2", "in_progress")
    b2 = c.create_status_label(s, "ב2", "blocked")
    assert c.move_status_label(s, a1, c.UP) is False  # first of its state, although b-labels are not above it
    assert c.move_status_label(s, b1, c.UP) is False
    assert c.move_status_label(s, a2, c.UP) is True
    order = [r["id"] for r in c.list_status_labels(s.conn)]
    assert order.index(a2) < order.index(a1)
    assert order.index(b1) < order.index(b2)  # the other state is unaffected
    assert [r["sort_order"] for r in c.list_status_labels(s.conn)] == [1, 2, 3, 4]
    assert c.move_status_label(s, b1, c.DOWN) is True
    assert c.move_status_label(s, b1, c.DOWN) is False
    refuse("invalid_value", c.move_status_label, s, a1, "diagonal")
    c.archive_status_label(s, b2)
    refuse("archived_item", c.move_status_label, s, b2, c.UP)


def test_reorder_status_labels(bare_session):
    s = bare_session
    ids = [c.create_status_label(s, n, st) for n, st in (("א", "waiting"), ("ב", "blocked"), ("ג", "waiting"))]
    c.reorder_status_labels(s, ids[::-1])
    assert [r["id"] for r in c.list_status_labels(s.conn)] == ids[::-1]
    refuse("invalid_value", c.reorder_status_labels, s, ids[:2])
    assert_default_invariant(s.conn)


def test_list_status_labels_filters_by_state_and_archive(bare_session):
    s = bare_session
    a = c.create_status_label(s, "א", "waiting")
    b = c.create_status_label(s, "ב", "waiting")
    d = c.create_status_label(s, "ג", "blocked")
    c.archive_status_label(s, a)
    assert [r["id"] for r in c.list_status_labels(s.conn, semantic="waiting")] == [b]
    assert [r["id"] for r in c.list_status_labels(s.conn, include_archived=True, semantic="waiting")] == [b, a]
    assert [r["id"] for r in c.list_status_labels(s.conn)] == [b, d]
    assert c.list_status_labels(s.conn, semantic="completed") == []


def test_random_status_label_operations_keep_one_default_per_state(bare_session):
    s = bare_session
    rng = random.Random(7)
    names = iter(f"תווית {i}" for i in range(500))
    created: list[int] = []
    had_label: set[str] = set()
    for _ in range(160):
        active = c.list_status_labels(s.conn)
        archived = [r["id"] for r in c.list_status_labels(s.conn, include_archived=True) if r["archived_at"]]
        action = rng.choice(["create", "create_default", "archive", "restore", "set_default", "move", "rename"])
        try:
            if action in ("create", "create_default") or not active:
                state = rng.choice(STATES)
                created.append(c.create_status_label(s, next(names), state, is_default=action == "create_default"))
                had_label.add(state)
            elif action == "archive":
                c.archive_status_label(s, rng.choice(active)["id"])
            elif action == "restore" and archived:
                c.restore_status_label(s, rng.choice(archived))
            elif action == "set_default":
                c.set_default_status_label(s, rng.choice(active)["id"])
            elif action == "move":
                c.move_status_label(s, rng.choice(active)["id"], rng.choice([c.UP, c.DOWN]))
            elif action == "rename":
                c.update_status_label(s, rng.choice(active)["id"], {"name": next(names)})
        except ValidationError as exc:
            assert exc.code == "state_needs_label"
        assert_default_invariant(s.conn)
        # a state that once had a label never ends up without a usable one
        assert had_label == {st for st in had_label if c.default_status_label(s.conn, st)}


def test_default_label_changes_never_touch_the_records_that_use_them(bare_session):
    s = bare_session
    a = c.create_status_label(s, "בעבודה", "in_progress")
    b = c.create_status_label(s, "בפיתוח", "in_progress")
    project = new_project(s, status_label_id=a, state="in_progress")
    task = new_task(s, project_id=project, status_label_id=a, state="in_progress")
    c.set_default_status_label(s, b)
    c.archive_status_label(s, a)
    for table, row_id in (("project", project), ("task", task)):
        row = row_dict(s.conn, table, row_id)
        assert row["status_label_id"] == a and row["state"] == "in_progress"
    assert c.usage_counts(s.conn, "status_label", a) == {"projects": 1, "tasks": 1}


# ================================================================================================ references


def test_ensure_active_on_every_classification_table(bare_session):
    s = bare_session
    make = {
        "category": lambda: c.create_category(s, "א"),
        "subject": lambda: c.create_subject(s, "א"),
        "tag": lambda: c.create_tag(s, "א"),
        "priority_level": lambda: c.create_priority(s, "א"),
        "status_label": lambda: c.create_status_label(s, "א", "blocked"),
    }
    assert set(make) == set(c.CLASSIFICATION_TABLES)
    for table, create in make.items():
        rid = create()
        assert c.ensure_active(s.conn, table, rid)["id"] == rid
        refuse("entity_not_found", c.ensure_active, s.conn, table, rid + 100)
        store.update(s, table, rid, {"archived_at": store.now()}, kind=table)
        error = refuse("archived_ref", c.ensure_active, s.conn, table, rid)
        assert error.params == {"entity": table, "id": rid} and error.user_message() == t("error.archived_ref")


def test_ensure_active_is_generic_over_tables_with_an_archive_column(bare_session):
    s = bare_session
    person = store.insert(s, "person", {"display_name": "דנה", "name_norm": store.norm("דנה")}, kind="person")
    assert c.ensure_active(s.conn, "person", person)["id"] == person
    store.update(s, "person", person, {"archived_at": store.now()}, kind="person")
    refuse("archived_ref", c.ensure_active, s.conn, "person", person)
    work_type = store.insert(s, "work_type", {"name": "סוג", "name_norm": "סוג"}, kind="work_type")
    assert c.ensure_active(s.conn, "work_type", work_type)["id"] == work_type


def test_ensure_active_refuses_unknown_tables_and_tables_without_archiving(bare_session):
    with pytest.raises(ValueError, match="unknown table"):
        c.ensure_active(bare_session.conn, "no_such_table", 1)
    with pytest.raises(ValueError, match="no archive"):
        c.ensure_active(bare_session.conn, "project_member", 1)


def test_check_assignment_rules(bare_session):
    s = bare_session
    live, retired = c.create_category(s, "חי"), c.create_category(s, "ישן")
    c.archive_category(s, retired)
    c.check_assignment(s.conn, "category", None)  # clearing
    c.check_assignment(s.conn, "category", None, retired)
    c.check_assignment(s.conn, "category", live)  # a new live value
    c.check_assignment(s.conn, "category", live, retired)  # switching away from an archived one
    c.check_assignment(s.conn, "category", retired, retired)  # keeping the archived one
    refuse("archived_ref", c.check_assignment, s.conn, "category", retired)
    refuse("archived_ref", c.check_assignment, s.conn, "category", retired, live)
    refuse("entity_not_found", c.check_assignment, s.conn, "category", 9999, live)


def test_usage_counts_per_table(bare_session):
    s = bare_session
    cat = c.create_category(s, "קטגוריה")
    sub = c.create_subject(s, "נושא")
    c.create_subject(s, "תת נושא", parent_id=sub)
    pr = c.create_priority(s, "דחוף")
    lab = c.create_status_label(s, "תווית", "blocked")
    tag = c.create_tag(s, "תגית")
    work_type = store.insert(s, "work_type", {"name": "סוג", "name_norm": "סוג", "default_category_id": cat}, kind="work_type")
    project = new_project(s, category_id=cat, subject_id=sub, priority_id=pr, status_label_id=lab)
    new_task(s, project_id=project, category_id=cat)
    new_task(s, "שנייה", project_id=project, category_id=cat, priority_id=pr)
    s.conn.execute("INSERT INTO project_tag (project_id, tag_id) VALUES (?, ?)", (project, tag))
    assert work_type
    assert c.usage_counts(s.conn, "category", cat) == {"projects": 1, "tasks": 2, "work_types": 1}
    assert c.usage_counts(s.conn, "subject", sub) == {"projects": 1, "tasks": 0, "subjects": 1}
    assert c.usage_counts(s.conn, "priority_level", pr) == {"projects": 1, "tasks": 1}
    assert c.usage_counts(s.conn, "status_label", lab) == {"projects": 1, "tasks": 0}
    assert c.usage_counts(s.conn, "tag", tag) == {"projects": 1, "tasks": 0}
    refuse("entity_not_found", c.usage_counts, s.conn, "category", 9999)
    with pytest.raises(ValueError, match="not a classification table"):
        c.usage_counts(s.conn, "project", 1)


# ================================================================================================ independence


def test_a_purchasing_task_in_an_rd_project_keeps_its_own_category(bare_session):
    """Category belongs to the record that carries it: nothing couples a task's category to its project's."""
    s = bare_session
    rd = c.create_category(s, "מחקר ופיתוח")
    purchasing = c.create_category(s, "רכש")
    project = new_project(s, "פרויקט חומרים", category_id=rd)
    task = new_task(s, "הזמנת ציוד", project_id=project, category_id=purchasing)
    other = new_task(s, "ניסוי", project_id=project)  # no category: it does NOT inherit the project's
    snapshot = {tbl: row_dict(s.conn, tbl, rid) for tbl, rid in (("project", project), ("task", task), ("task", other))}

    # every kind of classification change, on both categories
    c.update_category(s, rd, {"name": "מו״פ", "color": "#336699"})
    c.update_category(s, purchasing, {"name": "רכש וציוד"})
    c.move_category(s, purchasing, c.UP)
    c.reorder_categories(s, [rd, purchasing])
    c.archive_category(s, rd)
    c.archive_category(s, purchasing)
    c.restore_category(s, purchasing)
    c.create_category(s, "חדשה")

    assert row_dict(s.conn, "task", task)["category_id"] == purchasing
    assert row_dict(s.conn, "project", project)["category_id"] == rd
    assert row_dict(s.conn, "task", other)["category_id"] is None
    after = {tbl: row_dict(s.conn, tbl, rid) for tbl, rid in (("project", project), ("task", task), ("task", other))}
    assert after == snapshot  # byte for byte, updated_at included
    assert c.usage_counts(s.conn, "category", purchasing) == {"projects": 0, "tasks": 1, "work_types": 0}
    assert c.usage_counts(s.conn, "category", rd) == {"projects": 1, "tasks": 0, "work_types": 0}
    # new assignments are checked per record: the archived R&D category is refused for a new task, whatever its project has
    refuse("archived_ref", c.check_assignment, s.conn, "category", rd, None)


def test_classification_changes_never_write_to_tasks_or_projects(bare_session):
    s = bare_session
    cat = c.create_category(s, "א")
    sub = c.create_subject(s, "נושא")
    pri = c.create_priority(s, "דחוף")
    low = c.create_priority(s, "נמוך")
    lab = c.create_status_label(s, "א", "in_progress")
    lab2 = c.create_status_label(s, "ב", "in_progress")
    project = new_project(s, category_id=cat, subject_id=sub, priority_id=pri, status_label_id=lab, state="in_progress")
    task = new_task(s, project_id=project, category_id=cat, subject_id=sub, priority_id=pri, status_label_id=lab,
                    state="in_progress")
    before = [row_dict(s.conn, "project", project), row_dict(s.conn, "task", task)]
    c.update_category(s, cat, {"name": "ב"})
    c.archive_category(s, cat)
    child = c.create_subject(s, "תת נושא", parent_id=sub)
    c.update_subject(s, sub, {"name": "נושא ב"})
    c.reparent_subject(s, child, None)
    c.archive_subject(s, sub)
    c.move_priority(s, pri, c.DOWN)
    c.archive_priority(s, pri)
    c.reorder_priorities(s, [low])
    c.set_default_status_label(s, lab2)
    c.archive_status_label(s, lab)
    assert [row_dict(s.conn, "project", project), row_dict(s.conn, "task", task)] == before
    assert len([e for e in audit(s.conn) if e["entity_kind"] in ("task", "project")]) == 2  # just the two inserts


def test_services_have_no_coupling_to_tasks_or_projects_in_their_code():
    source = Path(c.__file__).read_text(encoding="utf-8")
    assert not re.search(r"(UPDATE|INSERT\s+INTO|DELETE\s+FROM)\s+(task|project|project_tag|task_tag)\b", source, re.I)
    assert not re.search(r"store\.(insert|update|set_archived)\(\s*session,\s*\"(task|project)\"", source)
    for name, fn in inspect.getmembers(c, inspect.isfunction):
        if fn.__module__ != c.__name__:
            continue
        coupled = {p for p in inspect.signature(fn).parameters if re.search(r"project|task|work_type", p)}
        assert not coupled, (name, coupled)


# ================================================================================================ read-only / atomicity


MUTATORS: dict[str, Callable] = {
    "create_category": lambda s: c.create_category(s, "א"),
    "update_category": lambda s: c.update_category(s, 1, {"name": "ב"}),
    "move_category": lambda s: c.move_category(s, 1, c.UP),
    "reorder_categories": lambda s: c.reorder_categories(s, [1]),
    "archive_category": lambda s: c.archive_category(s, 1),
    "restore_category": lambda s: c.restore_category(s, 1),
    "create_tag": lambda s: c.create_tag(s, "א"),
    "update_tag": lambda s: c.update_tag(s, 1, {"name": "ב"}),
    "archive_tag": lambda s: c.archive_tag(s, 1),
    "restore_tag": lambda s: c.restore_tag(s, 1),
    "create_subject": lambda s: c.create_subject(s, "א"),
    "update_subject": lambda s: c.update_subject(s, 1, {"name": "ב"}),
    "reparent_subject": lambda s: c.reparent_subject(s, 1, None),
    "move_subject": lambda s: c.move_subject(s, 1, c.UP),
    "reorder_subjects": lambda s: c.reorder_subjects(s, None, [1]),
    "archive_subject": lambda s: c.archive_subject(s, 1),
    "restore_subject": lambda s: c.restore_subject(s, 1),
    "create_priority": lambda s: c.create_priority(s, "א"),
    "update_priority": lambda s: c.update_priority(s, 1, {"name": "ב"}),
    "move_priority": lambda s: c.move_priority(s, 1, c.UP),
    "reorder_priorities": lambda s: c.reorder_priorities(s, [1]),
    "archive_priority": lambda s: c.archive_priority(s, 1),
    "restore_priority": lambda s: c.restore_priority(s, 1),
    "create_status_label": lambda s: c.create_status_label(s, "א", "blocked"),
    "update_status_label": lambda s: c.update_status_label(s, 1, {"name": "ב"}),
    "set_default_status_label": lambda s: c.set_default_status_label(s, 1),
    "move_status_label": lambda s: c.move_status_label(s, 1, c.UP),
    "reorder_status_labels": lambda s: c.reorder_status_labels(s, [1]),
    "archive_status_label": lambda s: c.archive_status_label(s, 1),
    "restore_status_label": lambda s: c.restore_status_label(s, 1),
}


def public_mutators():
    return {
        name
        for name, fn in inspect.getmembers(c, inspect.isfunction)
        if fn.__module__ == c.__name__
        and not name.startswith("_")
        and next(iter(inspect.signature(fn).parameters), None) == "session"
    }


def test_every_public_mutator_is_covered_by_the_read_only_test():
    assert public_mutators() == set(MUTATORS)


def test_read_only_session_refuses_every_mutator(ro_session):
    tables = ("category", "subject", "tag", "priority_level", "status_label", "audit_log")
    before = {tbl: table_count(ro_session.conn, tbl) for tbl in tables}
    for name, call in sorted(MUTATORS.items()):
        try:
            call(ro_session)
        except ReadOnlyWorkspace:
            continue
        pytest.fail(f"{name} did not refuse a read-only session")
    assert {tbl: table_count(ro_session.conn, tbl) for tbl in tables} == before


def test_read_only_refusal_comes_before_validation(ro_session):
    with pytest.raises(ReadOnlyWorkspace):
        c.create_category(ro_session, "")
    with pytest.raises(ReadOnlyWorkspace):
        c.create_status_label(ro_session, "א", "not a state")
    with pytest.raises(ReadOnlyWorkspace):
        c.update_status_label(ro_session, 1, {"semantic": "blocked"})
    with pytest.raises(ReadOnlyWorkspace):
        c.move_priority(ro_session, 1, "sideways")


def test_reads_work_in_a_read_only_session(ro_session):
    conn = ro_session.conn
    for listing in (c.list_categories, c.list_tags, c.list_priorities, c.list_status_labels, c.list_subjects, c.subject_tree):
        assert isinstance(listing(conn, True), list)
        assert isinstance(listing(conn), list)
    assert c.get_category(conn, 99999) is None and c.get_tag(conn, 99999) is None
    assert c.get_subject(conn, 99999) is None and c.get_priority(conn, 99999) is None
    assert c.get_status_label(conn, 99999) is None
    refuse("entity_not_found", c.ensure_active, conn, "category", 99999)


def test_a_failed_create_priority_leaves_nothing_behind(bare_session, monkeypatch):
    s = bare_session
    prios(s, "א", "ב")
    audited = len(audit(s.conn))
    fail_on_nth_update(monkeypatch, 1)  # the renumbering after the insert
    with pytest.raises(Boom):
        c.create_priority(s, "ראשון", rank=1)
    monkeypatch.undo()
    assert ranks(s.conn) == [("א", 1), ("ב", 2)] and len(audit(s.conn)) == audited


def test_a_failed_archive_of_a_default_label_leaves_the_default_in_place(bare_session, monkeypatch):
    s = bare_session
    a = c.create_status_label(s, "א", "blocked")
    c.create_status_label(s, "ב", "blocked")
    audited = len(audit(s.conn))
    fail_on_nth_update(monkeypatch, 2)  # archiving succeeds, promoting the other label fails
    with pytest.raises(Boom):
        c.archive_status_label(s, a)
    monkeypatch.undo()
    row = c.get_status_label(s.conn, a)
    assert row["archived_at"] is None and row["is_default"] == 1
    assert len(audit(s.conn)) == audited
    assert_default_invariant(s.conn)


def test_a_failed_default_swap_keeps_the_old_default(bare_session, monkeypatch):
    s = bare_session
    a = c.create_status_label(s, "א", "blocked")
    b = c.create_status_label(s, "ב", "blocked")
    fail_on_nth_update(monkeypatch, 2)  # demote works, promote fails
    with pytest.raises(Boom):
        c.set_default_status_label(s, b)
    monkeypatch.undo()
    assert c.default_status_label(s.conn, "blocked")["id"] == a


def test_services_compose_inside_an_outer_transaction(bare_session):
    from researchmanager.database.connection import tx

    s = bare_session
    with pytest.raises(Boom), tx(s.conn):
        c.create_category(s, "א")
        c.create_priority(s, "ב")
        raise Boom
    assert table_count(s.conn, "category") == 0 and table_count(s.conn, "priority_level") == 0
    assert audit(s.conn, "category") == [] and audit(s.conn, "priority_level") == []


# ================================================================================================ seeded workspace, audit, catalog


def test_everything_works_on_the_default_seeded_workspace(session):
    """The seed may or may not contain classification rows: invariants must hold either way."""
    s = session
    p = c.create_priority(s, "עדיפות חדשה לבדיקה", rank=1)
    c.move_priority(s, p, c.DOWN)
    c.archive_priority(s, p)
    c.restore_priority(s, p)
    assert_contiguous(s.conn)
    label = c.create_status_label(s, "תווית חדשה לבדיקה", "in_progress")
    c.set_default_status_label(s, label)
    assert c.default_status_label(s.conn, "in_progress")["id"] == label
    assert_default_invariant(s.conn)
    cat = c.create_category(s, "קטגוריה חדשה לבדיקה")
    sub = c.create_subject(s, "נושא חדש לבדיקה")
    c.reparent_subject(s, c.create_subject(s, "תת נושא לבדיקה"), sub)
    c.archive_category(s, cat)
    assert cat not in [r["id"] for r in c.list_categories(s.conn)]


def test_every_declared_operation_is_emitted_and_has_a_hebrew_label(bare_session):
    s = bare_session
    cat = c.create_category(s, "א")
    cat2 = c.create_category(s, "ב")
    c.update_category(s, cat, {"name": "א א"})
    c.move_category(s, cat2, c.UP)
    c.archive_category(s, cat)
    c.restore_category(s, cat)
    sub = c.create_subject(s, "נושא")
    child = c.create_subject(s, "תת", parent_id=sub)
    child2 = c.create_subject(s, "תת שני", parent_id=sub)
    loose = c.create_subject(s, "תלוש")
    c.update_subject(s, sub, {"name": "נושא א"})
    c.move_subject(s, child2, c.UP)
    c.reparent_subject(s, loose, child)
    c.archive_subject(s, sub)
    c.restore_subject(s, sub)
    tag = c.create_tag(s, "תגית")
    c.update_tag(s, tag, {"name": "תגית א"})
    c.archive_tag(s, tag)
    c.restore_tag(s, tag)
    p1, p2 = c.create_priority(s, "א"), c.create_priority(s, "ב")
    c.update_priority(s, p1, {"name": "א א"})
    c.move_priority(s, p2, c.UP)
    c.archive_priority(s, p1)
    c.restore_priority(s, p1)
    l1 = c.create_status_label(s, "א", "blocked")
    l2 = c.create_status_label(s, "ב", "blocked")
    c.update_status_label(s, l1, {"name": "א א"})
    c.move_status_label(s, l2, c.UP)
    c.set_default_status_label(s, l2)
    c.archive_status_label(s, l1)
    c.restore_status_label(s, l1)
    emitted = {r["operation"] for r in audit(s.conn) if r["entity_kind"] in c.CLASSIFICATION_TABLES}
    assert emitted == set(c.AUDIT_OPERATIONS)
    for op in c.AUDIT_OPERATIONS:
        assert has_key(f"audit.op.{op}"), op
        assert t(f"audit.op.{op}").strip()
    assert len(set(c.AUDIT_OPERATIONS)) == len(c.AUDIT_OPERATIONS)


def test_audit_rows_carry_the_entity_kind_and_the_actor(bare_session):
    s = bare_session
    cat = c.create_category(s, "א")
    pri = c.create_priority(s, "ב")
    lab = c.create_status_label(s, "ג", "waiting")
    sub = c.create_subject(s, "ד")
    tag = c.create_tag(s, "ה")
    for kind, rid in (("category", cat), ("priority_level", pri), ("status_label", lab), ("subject", sub), ("tag", tag)):
        entries = audit(s.conn, kind, rid)
        assert len(entries) >= 1 and all(e["actor_label"] == "בודק" for e in entries), kind


def test_every_error_code_raised_by_the_module_has_a_hebrew_message():
    source = Path(c.__file__).read_text(encoding="utf-8")
    codes = set(re.findall(r"ValidationError\(\s*\"([a-z_]+)\"", source))
    expected = {
        "required", "invalid_value", "invalid_color", "duplicate_name", "entity_not_found", "cycle",
        "archived_ref", "archived_item", "subject_too_deep", "state_needs_label", "semantic_locked",
    }
    assert expected <= codes
    for code in codes:
        assert has_key(f"error.{code}"), code


def test_new_error_messages_render_with_their_parameters():
    too_deep = ValidationError("subject_too_deep", limit=6).user_message()
    assert "6" in too_deep
    needs = ValidationError("state_needs_label", state="blocked", state_label=t("classification.state.blocked")).user_message()
    assert t("classification.state.blocked") in needs
    for code in ("invalid_color", "semantic_locked", "archived_item"):
        assert ValidationError(code).user_message() == t(f"error.{code}")


def test_every_execution_state_has_a_label_in_the_catalog():
    for state in STATES:
        assert t(f"classification.state.{state}").strip()


# ================================================================================================ text hygiene: invisible characters

RLM, LRM, ALM, ZWSP, ZWJ, ZWNJ, BOM, SHY = "‏", "‎", "؜", "​", "‍", "‌", "﻿", "­"
LRI, RLI, FSI, PDI = "⁦", "⁧", "⁨", "⁩"
LRE, RLE, PDF, LRO, RLO, WJ = "‪", "‫", "‬", "‭", "‮", "⁠"
INVISIBLE = [RLM, LRM, ALM, ZWSP, ZWJ, ZWNJ, BOM, SHY, LRI, RLI, FSI, PDI, LRE, RLE, PDF, LRO, RLO, WJ]
BLANK_GLYPHS = ["ㅤ", "ᅟ", "ᅠ", "ﾠ", "⠀"]


@pytest.mark.parametrize("char", INVISIBLE)
def test_invisible_format_characters_are_removed_before_a_name_is_stored(env, char):
    rid = env.create(f"{char}רכש{char} כללי{char}")
    row = env.get(rid)
    assert row["name"] == "רכש כללי" and row["name_norm"] == c.name_key("רכש כללי")
    assert not any(ord(ch) in (0x200E, 0x200F, 0x2066, 0x2067, 0x2068, 0x2069) for ch in row["name"])
    assert json.loads(audit(env.conn, env.kind.table, rid)[0]["changes_json"])["name"] == [None, "רכש כללי"]
    renamed = f"{LRI}שם חדש{PDI}"
    env.update(rid, {"name": renamed})
    assert env.get(rid)["name"] == "שם חדש"


@pytest.mark.parametrize(
    "text", [*INVISIBLE, *BLANK_GLYPHS, "".join(INVISIBLE), f" {ZWSP} ", f"{RLM}{RLM}", f"{LRI}{PDI}", "ְִ"]
)
def test_a_name_with_nothing_visible_is_required(env, text):
    keep = env.create("קיים")
    before = (env.count(), table_count(env.conn, "audit_log"))
    refuse("required", env.create, text)
    refuse("required", env.update, keep, {"name": text})
    assert (env.count(), table_count(env.conn, "audit_log")) == before
    assert env.get(keep)["name"] == "קיים"


@pytest.mark.parametrize(
    "variant",
    [f"רכש{RLM}", f"{RLM}רכש", f"{RLI}רכש{PDI}", f"רכש{LRM}", f"ר{RLM}כש", f"ר{ZWJ}כ{ZWNJ}ש", f"רכ{BOM}ש", "רכשㅤ", "רֶכֶשׁ"],
)
def test_invisible_characters_cannot_defeat_the_name_uniqueness_rule(env, variant):
    first = env.create("רכש")
    refuse("duplicate_name", env.create, variant)
    other = env.create("אחר")
    refuse("duplicate_name", env.update, other, {"name": variant})
    env.archive(first)
    clone = env.create(variant)  # the archived row no longer holds the name
    assert c.name_key(env.get(clone)["name"]) == c.name_key("רכש")
    refuse("duplicate_name", env.restore, first)
    assert env.count() == (1 if env.kind.setup else 0) + 3


def test_the_unique_name_rule_is_per_parent_for_subjects_with_invisible_characters(bare_session):
    s = bare_session
    a, b = c.create_subject(s, "א"), c.create_subject(s, "ב")
    c.create_subject(s, "משותף", parent_id=a)
    refuse("duplicate_name", c.create_subject, s, f"{RLM}משותף{RLM}", parent_id=a)
    assert c.create_subject(s, f"{RLM}משותף{RLM}", parent_id=b)  # another parent: the same name is fine


@pytest.mark.parametrize("junk", ["\ud800", "\udc80", "￾", "￿", "\x00", "\x01", "\x07", "\x1b", "\x7f", "\x9f"])
def test_unstorable_characters_are_invalid_values_not_crashes(env, junk):
    keep = env.create("קיים")
    before = (env.count(), table_count(env.conn, "audit_log"))
    refuse("invalid_value", env.create, f"אב{junk}גד")
    refuse("invalid_value", env.update, keep, {"name": f"אב{junk}גד"})
    assert (env.count(), table_count(env.conn, "audit_log")) == before
    assert not env.conn.in_transaction


@pytest.mark.parametrize("bad", [5, 1.5, b"abc", ["א"], True, object()])
def test_a_non_text_name_is_invalid_not_coerced(env, bad):
    refuse("invalid_value", env.create, bad)
    assert env.count() == (1 if env.kind.setup else 0)


def test_none_is_a_missing_name(env):
    refuse("required", env.create, None)


def test_a_zero_width_joiner_inside_an_emoji_sequence_falls_apart_into_single_emoji(env):
    rid = env.create("👨‍👩 צוות")
    assert env.get(rid)["name"] == "👨👩 צוות"


def test_the_name_length_limit_is_counted_after_cleaning(env):
    rid = env.create(RLM * 30 + "א" * c.NAME_MAX + ZWSP * 30)
    assert len(env.get(rid)["name"]) == c.NAME_MAX
    refuse("too_long", env.create, "ב" * (c.NAME_MAX + 1) + RLM)


# ================================================================================================ name keys: quotes and dashes


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("מו״פ", 'מו"פ'),  # gershayim as the spec writes it / as a Hebrew keyboard types it
        ("ד׳", "ד'"),  # geresh
        ("מו״פ", "מו“פ"),
        ("מו״פ", "מו”פ"),
        ("ד׳", "ד’"),
        ("ד׳", "ד‘"),
        ("תל־אביב", "תל-אביב"),  # maqaf
        ("תל–אביב", "תל-אביב"),  # en dash
        ("תל—אביב", "תל‐אביב"),
        ("תל‑אביב", "תל−אביב"),
    ],
)
def test_typographic_quotes_and_dashes_are_the_same_name_as_the_typed_ones(env, first, second):
    rid = env.create(first)
    refuse("duplicate_name", env.create, second)
    assert env.get(rid)["name"] == first  # displayed exactly as typed
    assert env.get(rid)["name_norm"] == c.name_key(second)
    other = env.create("אחר")
    refuse("duplicate_name", env.update, other, {"name": second})


def test_name_key_folds_what_a_person_cannot_tell_apart():
    assert c.name_key("  מו״פ  ") == 'מו"פ'
    assert c.name_key("רֶכֶשׁ") == "רכש"
    assert c.name_key("שלום") == c.name_key("שלומ")
    assert c.name_key(f"{RLI}Café{PDI}") == c.name_key("CAFÉ")
    assert c.name_key(None) == "" and c.name_key("") == "" and c.name_key(f" {RLM} ") == ""
    assert c.name_key("a   b\t c") == "a b c"
    assert c.name_key("ß") == "ss"
    assert c.name_key("ab") != c.name_key("a-b") != c.name_key("a b")  # punctuation is not dropped, only unified


def test_name_key_is_what_name_norm_holds_for_every_table(bare_session):
    s = bare_session
    ids = {
        "category": c.create_category(s, "מו״פ"), "tag": c.create_tag(s, "מו״פ"),
        "subject": c.create_subject(s, "מו״פ"), "priority_level": c.create_priority(s, "מו״פ"),
        "status_label": c.create_status_label(s, "מו״פ", "in_progress"),
    }
    for table, row_id in ids.items():
        assert row_dict(s.conn, table, row_id)["name_norm"] == 'מו"פ'


def test_strip_invisible_and_illegal_character_helpers():
    assert c.strip_invisible(f"{RLM}א{ZWSP}ב{LRI}ג{PDI}") == "אבג"
    assert c.strip_invisible("אㅤב") == "א ב"
    assert c.strip_invisible("plain text 123") == "plain text 123"
    for ok in ("abc", "אבג", "á", "😀"):
        assert c.illegal_character(ok) is False
    for bad in ("a\x00", "a\x1b", "a\x7f", "a\x9f", "a\ud800", "a￾", "a￿", "a\n", "a\t", "a\x0b"):
        assert c.illegal_character(bad) is True, ascii(bad)
    assert c.illegal_character("a\nb\tc", multiline=True) is False
    assert c.illegal_character("a\x0bb", multiline=True) is True and c.illegal_character("a\x00", multiline=True) is True


def test_clean_line_rules():
    assert c.clean_line(None) is None
    assert c.clean_line("   ") is None and c.clean_line(f"{RLM}") is None and c.clean_line("ְ") is None
    assert c.clean_line("  a \n b\t") == "a b"
    assert c.clean_line("abc", max_len=3) == "abc"
    refuse("too_long", c.clean_line, "abcd", max_len=3, field="x")
    refuse("required", c.clean_line, "  ", required=True)
    refuse("invalid_value", c.clean_line, 5)
    refuse("invalid_value", c.clean_line, "a\x00")
    assert refuse("invalid_value", c.clean_line, "a\ud800", field="phone").params["field"] == "phone"


# ================================================================================================ reorder input is validated


REORDERS = {
    "category": lambda s, ids: c.reorder_categories(s, ids),
    "priority": lambda s, ids: c.reorder_priorities(s, ids),
    "status_label": lambda s, ids: c.reorder_status_labels(s, ids),
    "subject": lambda s, ids: c.reorder_subjects(s, None, ids),
}


@pytest.fixture
def one_of_each(bare_session):
    s = bare_session
    c.create_category(s, "א")
    c.create_priority(s, "דחוף")
    c.create_status_label(s, "בעבודה", "in_progress")
    c.create_subject(s, "נושא")
    return s


@pytest.mark.parametrize(
    "bad",
    [["a"], [None], ["1"], [1.0], [True], [[1]], [1, "x"], 5, 1.5, None, "1", "12", b"\x01", {1}, {1: 2}, (i for i in [1]), object()],
    ids=lambda v: type(v).__name__ + ascii(v)[:12] if not callable(getattr(v, "__next__", None)) else "generator",
)
def test_reorder_refuses_anything_but_a_sequence_of_integers(one_of_each, bad):
    s = one_of_each
    before = [tuple(r) for r in s.conn.execute("SELECT * FROM category")]
    audits = table_count(s.conn, "audit_log")
    for name, reorder in REORDERS.items():
        refuse("invalid_value", reorder, s, bad)
        assert not s.conn.in_transaction, name
    assert [tuple(r) for r in s.conn.execute("SELECT * FROM category")] == before
    assert table_count(s.conn, "audit_log") == audits


def test_reorder_accepts_a_tuple_a_list_and_a_range_of_real_ids(bare_session):
    s = bare_session
    ids = [c.create_category(s, f"ק{i}") for i in range(3)]
    c.reorder_categories(s, tuple(reversed(ids)))
    assert [r["id"] for r in c.list_categories(s.conn)] == ids[::-1]
    c.reorder_categories(s, list(ids))
    assert [r["id"] for r in c.list_categories(s.conn)] == ids
    only = bare_session.conn.execute("SELECT COUNT(*) FROM priority_level").fetchone()[0]
    assert only == 0
    c.reorder_priorities(s, [])  # an empty set of priorities is exactly the (empty) active set
    c.reorder_priorities(s, range(0))


def test_reorder_subjects_refuses_a_garbage_parent_id(bare_session):
    s = bare_session
    root = c.create_subject(s, "שורש")
    kid = c.create_subject(s, "ילד", parent_id=root)
    for bad in ("1", 1.0, True, [root], b"1", object()):
        refuse("invalid_value", c.reorder_subjects, s, bad, [kid])
    refuse("entity_not_found", c.reorder_subjects, s, 9999, [])
    c.reorder_subjects(s, root, [kid])
    c.reorder_subjects(s, None, [root])


# ================================================================================================ restore returns to its place


def _names(rows):
    return [r["name"] for r in rows]


def test_a_restored_category_returns_where_it_was(bare_session):
    s = bare_session
    a, b, cc, d = (c.create_category(s, n) for n in "אבגד")
    c.archive_category(s, b)
    audits = len(audit(s.conn, "category"))
    c.restore_category(s, b)
    assert [r["id"] for r in c.list_categories(s.conn)] == [a, b, cc, d]
    assert ops(s.conn, "category", b)[-1] == "category_restored"
    assert len(audit(s.conn, "category")) == audits + 1  # nothing else had to move
    assert [r["sort_order"] for r in c.list_categories(s.conn)] == [1, 2, 3, 4]


def test_a_restored_category_never_ties_with_a_live_one(bare_session):
    """Archiving leaves a stale number; a later move renumbers the live rows and the stale one ties."""
    s = bare_session
    a, b, cc, d = (c.create_category(s, n) for n in "אבגד")
    c.archive_category(s, b)  # live: א=1, ג=3, ד=4; ב keeps 2
    assert c.move_category(s, d, c.UP)  # live renumbered: א=1, ד=2, ג=3  -> ב's old 2 is now taken by ד
    c.restore_category(s, b)
    rows = c.list_categories(s.conn)
    assert [r["id"] for r in rows] == [a, b, d, cc]  # back right after א, ahead of the row that took its number
    orders = [r["sort_order"] for r in rows]
    assert orders == sorted(set(orders)) and orders == [1, 2, 3, 4]  # distinct and contiguous: nothing arbitrary


def test_restoring_everything_after_heavy_reordering_keeps_a_strict_total_order(bare_session):
    s = bare_session
    rnd = random.Random(7)
    ids = [c.create_category(s, f"ק{i}") for i in range(8)]
    for _ in range(60):
        row_id = rnd.choice(ids)
        action = rnd.choice(["archive", "restore", "up", "down", "reorder"])
        if action == "archive":
            c.archive_category(s, row_id)
        elif action == "restore":
            c.restore_category(s, row_id)
        elif action in ("up", "down"):
            live = {r["id"] for r in c.list_categories(s.conn)}
            if row_id in live:
                c.move_category(s, row_id, c.UP if action == "up" else c.DOWN)
        else:
            live = [r["id"] for r in c.list_categories(s.conn)]
            rnd.shuffle(live)
            c.reorder_categories(s, live)
        live_rows = c.list_categories(s.conn)
        orders = [r["sort_order"] for r in live_rows]
        # a restore never leaves two live rows with the same number, whatever happened before
        assert len(orders) == len(set(orders)), (action, orders)
    for row_id in ids:
        c.restore_category(s, row_id)
    orders = [r["sort_order"] for r in c.list_categories(s.conn)]
    assert len(orders) == 8 and len(set(orders)) == 8 and orders == sorted(orders)


def test_a_restored_subject_returns_among_its_own_siblings(bare_session):
    s = bare_session
    root = c.create_subject(s, "שורש")
    other = c.create_subject(s, "אחר")
    kids = [c.create_subject(s, f"ילד {i}", parent_id=root) for i in range(4)]
    stranger = c.create_subject(s, "זר", parent_id=other)
    c.archive_subject(s, kids[1])
    assert c.move_subject(s, kids[3], c.UP)  # renumbers the live children: 0=1, 3=2, 2=3 (kids[1] kept 2)
    stranger_before = row_dict(s.conn, "subject", stranger)
    c.restore_subject(s, kids[1])
    assert [n.id for n in c.subject_tree(s.conn)[0].children] == [kids[0], kids[1], kids[3], kids[2]]
    orders = [n.sort_order for n in c.subject_tree(s.conn)[0].children]
    assert orders == [1, 2, 3, 4]
    assert row_dict(s.conn, "subject", stranger) == stranger_before  # other parents are never touched


def test_a_restored_status_label_returns_to_its_place_without_taking_the_default(bare_session):
    s = bare_session
    a = c.create_status_label(s, "א", "in_progress")
    b = c.create_status_label(s, "ב", "in_progress")
    cc = c.create_status_label(s, "ג", "in_progress")
    d = c.create_status_label(s, "ד", "blocked")
    c.archive_status_label(s, b)
    assert c.move_status_label(s, cc, c.UP)  # ג swaps with א and the live rows are renumbered: ג=1, א=2, ד=3
    c.restore_status_label(s, b)  # ב kept 2, which א now holds: ב goes first among them
    assert [r["id"] for r in c.list_status_labels(s.conn)] == [cc, b, a, d]
    assert [r["sort_order"] for r in c.list_status_labels(s.conn)] == [1, 2, 3, 4]
    assert c.default_status_label(s.conn, "in_progress")["id"] == a and c.get_status_label(s.conn, b)["is_default"] == 0


def test_restoring_a_live_row_changes_nothing_and_writes_nothing(bare_session):
    s = bare_session
    ids = [c.create_category(s, n) for n in "אב"]
    sub = c.create_subject(s, "נ")
    lab = c.create_status_label(s, "ל", "waiting")
    before = table_count(s.conn, "audit_log")
    c.restore_category(s, ids[0])
    c.restore_subject(s, sub)
    c.restore_status_label(s, lab)
    assert table_count(s.conn, "audit_log") == before
