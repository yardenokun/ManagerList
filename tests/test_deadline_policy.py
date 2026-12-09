"""Deadline threshold policy: the deadline_policy table, precedence resolution, validation, audit, read-only."""

from __future__ import annotations

import itertools
import json
import sqlite3

import pytest

from researchmanager.core import deadlines as dl
from researchmanager.core import store
from researchmanager.core import workspace as ws
from researchmanager.core.deadlines import (
    DEFAULT_POLICY,
    DeadlineInput,
    Policy,
    PolicyBook,
    PolicySource,
    clear_policy,
    effective_policy,
    find_orphan_policies,
    get_policy,
    list_policies,
    purge_orphan_policies,
    set_policy,
)
from researchmanager.database.connection import tx
from researchmanager.errors import ReadOnlyWorkspace, ValidationError

BAD_SCOPES = ["", "global", "Workspace", "user", None, 3, ["task"]]


# --------------------------------------------------------------------------- helpers


def add_type(session, name: str) -> int:
    return store.insert(session, "work_type", {"name": name, "name_norm": store.norm(name)}, kind="work_type")


def add_project(session, name: str, parent_id: int | None = None, work_type_id: int | None = None) -> int:
    values = {"name": name, "name_norm": store.norm(name), "parent_id": parent_id, "work_type_id": work_type_id}
    return store.insert(session, "project", values, kind="project")


def add_task(session, title: str, project_id: int | None = None, work_type_id: int | None = None, **extra) -> int:
    values = {"title": title, "title_norm": store.norm(title), "project_id": project_id, "work_type_id": work_type_id}
    return store.insert(session, "task", {**values, **extra}, kind="task")


def policy_rows(session) -> list[sqlite3.Row]:
    return session.conn.execute("SELECT * FROM deadline_policy ORDER BY id").fetchall()


def audit_rows(session) -> list[sqlite3.Row]:
    return session.conn.execute(
        "SELECT * FROM audit_log WHERE entity_kind = 'deadline_policy' ORDER BY id"
    ).fetchall()


def snapshot(session) -> tuple[list[tuple], int]:
    rows = [tuple(r) for r in policy_rows(session)]
    return rows, len(audit_rows(session))


class World:
    """Workspace policy, a three-level project chain R > C > G, a work type T and a task K in G of type T."""

    def __init__(self, session) -> None:
        self.session = session
        self.type_id = add_type(session, "סוג לניסוי")
        self.other_type_id = add_type(session, "סוג אחר")
        self.root_id = add_project(session, "פרויקט שורש")
        self.child_id = add_project(session, "תת-פרויקט", self.root_id)
        self.leaf_id = add_project(session, "תת-תת-פרויקט", self.child_id, work_type_id=self.type_id)
        self.task_id = add_task(session, "משימה", self.leaf_id, self.type_id)

    def set(self, scope: str, scope_id: int | None, approaching: int, extended: int, suppress: bool = False) -> int:
        return set_policy(self.session, scope, scope_id, approaching, extended, suppress)


@pytest.fixture
def world(bare_session) -> World:
    return World(bare_session)


# --------------------------------------------------------------------------- set / get / clear


@pytest.mark.parametrize("scope", ["workspace", "project", "work_type", "task"])
def test_set_get_clear_roundtrip_for_every_scope(world, scope):
    target = {
        "workspace": None,
        "project": world.child_id,
        "work_type": world.type_id,
        "task": world.task_id,
    }[scope]
    assert get_policy(world.session.conn, scope, target) is None
    row_id = set_policy(world.session, scope, target, 7, 2, True)
    record = get_policy(world.session.conn, scope, target)
    assert record == dl.PolicyRecord(scope, target, Policy(7, 2, True), row_id)
    assert clear_policy(world.session, scope, target) is True
    assert get_policy(world.session.conn, scope, target) is None
    assert clear_policy(world.session, scope, target) is False  # nothing left to clear


def test_set_policy_is_an_upsert_with_one_row_per_scope_and_item(world):
    first = world.set("task", world.task_id, 5, 5)
    again = world.set("task", world.task_id, 9, 1, True)
    assert again == first
    other = world.set("project", world.leaf_id, 5, 5)
    ws_row = world.set("workspace", None, 1, 1)
    ws_again = world.set("workspace", None, 2, 2)
    assert ws_again == ws_row
    assert len({first, other, ws_row}) == 3
    assert len(policy_rows(world.session)) == 3
    assert get_policy(world.session.conn, "task", world.task_id).policy == Policy(9, 1, True)
    assert get_policy(world.session.conn, "workspace").policy == Policy(2, 2, False)


def test_suppress_alerts_defaults_to_false_and_reason_is_optional(world):
    set_policy(world.session, "workspace", None, 4, 4)
    assert get_policy(world.session.conn, "workspace").policy.suppress_alerts is False


@pytest.mark.parametrize(("approaching", "extended"), [(0, 0), (0, 365), (365, 0), (365, 365), (1, 364)])
def test_range_boundaries_are_accepted(world, approaching, extended):
    world.set("workspace", None, approaching, extended)
    assert get_policy(world.session.conn, "workspace").policy == Policy(approaching, extended)


def test_list_policies_returns_every_row_in_creation_order(world):
    assert list_policies(world.session.conn) == []
    a = world.set("workspace", None, 1, 1)
    b = world.set("task", world.task_id, 2, 2)
    c = world.set("project", world.root_id, 3, 3)
    assert [r.row_id for r in list_policies(world.session.conn)] == [a, b, c]
    assert [r.scope for r in list_policies(world.session.conn)] == ["workspace", "task", "project"]


# --------------------------------------------------------------------------- validation (nothing is written on refusal)


@pytest.mark.parametrize("bad", [-1, 366, 1000, 1.5, "3", None, True, [3]])
@pytest.mark.parametrize("which", ["approaching", "extended"])
def test_out_of_range_or_mistyped_thresholds_are_refused_without_writing(world, which, bad):
    before = snapshot(world.session)
    args = {"approaching": 3, "extended": 3, which: bad}
    with pytest.raises(ValidationError) as exc:
        set_policy(world.session, "task", world.task_id, args["approaching"], args["extended"])
    assert exc.value.code == f"bad_{which}_days"
    assert exc.value.params["minimum"] == 0 and exc.value.params["maximum"] == 365
    assert snapshot(world.session) == before


@pytest.mark.parametrize("bad", ["yes", 2, -1, None, 1.0, []])
def test_invalid_suppress_alerts_is_refused(world, bad):
    with pytest.raises(ValidationError) as exc:
        set_policy(world.session, "workspace", None, 3, 3, bad)
    assert exc.value.code == "invalid_value"
    assert policy_rows(world.session) == []


def test_zero_and_one_are_accepted_for_suppress_alerts(world):
    set_policy(world.session, "workspace", None, 3, 3, 1)
    assert get_policy(world.session.conn, "workspace").policy.suppress_alerts is True
    set_policy(world.session, "workspace", None, 3, 3, 0)
    assert get_policy(world.session.conn, "workspace").policy.suppress_alerts is False


@pytest.mark.parametrize("scope", BAD_SCOPES)
def test_unknown_scope_is_refused_everywhere(world, scope):
    for call in (
        lambda: set_policy(world.session, scope, 1, 3, 3),
        lambda: clear_policy(world.session, scope, 1),
        lambda: get_policy(world.session.conn, scope, 1),
    ):
        with pytest.raises(ValidationError) as exc:
            call()
        assert exc.value.code == "bad_policy_scope"
    assert policy_rows(world.session) == []


@pytest.mark.parametrize(
    ("scope", "scope_id"),
    [
        ("workspace", 1),  # workspace takes no item
        ("workspace", 0),
        ("project", None),  # every other scope needs one
        ("work_type", None),
        ("task", None),
        ("task", "1"),
        ("task", 1.0),
        ("project", True),
        ("work_type", [1]),
    ],
)
def test_scope_id_must_fit_the_scope(world, scope, scope_id):
    for call in (
        lambda: set_policy(world.session, scope, scope_id, 3, 3),
        lambda: clear_policy(world.session, scope, scope_id),
        lambda: get_policy(world.session.conn, scope, scope_id),
    ):
        with pytest.raises(ValidationError) as exc:
            call()
        assert exc.value.code == "bad_policy_target"
    assert policy_rows(world.session) == []


@pytest.mark.parametrize("scope", ["project", "work_type", "task"])
@pytest.mark.parametrize("missing", [999_999, 0, -1])
def test_missing_target_rows_are_refused(world, scope, missing):
    before = snapshot(world.session)
    with pytest.raises(ValidationError) as exc:
        set_policy(world.session, scope, missing, 3, 3)
    assert exc.value.code == "entity_not_found"
    assert snapshot(world.session) == before


def test_target_must_exist_in_its_own_table_not_just_any_table(world):
    # the type id is not a task id: ids of different tables never alias each other
    big = max(world.task_id, world.leaf_id, world.type_id) + 100
    for scope in ("project", "work_type", "task"):
        with pytest.raises(ValidationError):
            set_policy(world.session, scope, big, 3, 3)


@pytest.mark.parametrize("scope", ["project", "work_type", "task"])
def test_archived_targets_are_refused_but_can_be_cleaned_up_and_restored(world, scope):
    target, table, kind = {
        "project": (world.child_id, "project", "project"),
        "work_type": (world.type_id, "work_type", "work_type"),
        "task": (world.task_id, "task", "task"),
    }[scope]
    world.set(scope, target, 8, 8)
    store.set_archived(world.session, table, target, True, kind=kind)
    with pytest.raises(ValidationError) as exc:
        world.set(scope, target, 9, 9)  # neither a new value nor the old one
    assert exc.value.code == "archived_ref"
    assert get_policy(world.session.conn, scope, target).policy == Policy(8, 8)  # untouched
    # still readable for history, and removable
    assert effective_policy(world.session.conn, **{f"{scope}_id": target}).policy == Policy(8, 8)
    assert clear_policy(world.session, scope, target) is True
    store.set_archived(world.session, table, target, False, kind=kind)
    world.set(scope, target, 9, 9)  # live again
    assert get_policy(world.session.conn, scope, target).policy == Policy(9, 9)


# --------------------------------------------------------------------------- audit and atomicity


def test_audit_rows_record_create_update_and_clear(world):
    row_id = set_policy(world.session, "project", world.child_id, 7, 2, False, reason="סיבת בדיקה")
    set_policy(world.session, "project", world.child_id, 7, 5, True)
    clear_policy(world.session, "project", world.child_id, reason="ניקוי")
    created, updated, cleared = audit_rows(world.session)

    assert (created["operation"], updated["operation"], cleared["operation"]) == (
        "deadline_policy_created",
        "deadline_policy_updated",
        "deadline_policy_cleared",
    )
    for row in (created, updated, cleared):
        assert row["entity_kind"] == "deadline_policy"
        assert row["entity_id"] == row_id
        assert row["actor_label"] == "בודק"
        assert row["occurred_at"]
    assert created["reason"] == "סיבת בדיקה" and cleared["reason"] == "ניקוי" and updated["reason"] is None

    made = json.loads(created["changes_json"])
    assert made["scope"] == [None, "project"] and made["scope_id"] == [None, world.child_id]
    assert made["approaching_days"] == [None, 7] and made["extended_days"] == [None, 2]
    assert json.loads(updated["changes_json"]) == {"extended_days": [2, 5], "suppress_alerts": [0, 1]}
    gone = json.loads(cleared["changes_json"])
    assert gone["scope"] == ["project", None] and gone["scope_id"] == [world.child_id, None]
    assert gone["approaching_days"] == [7, None] and gone["extended_days"] == [5, None]


def test_every_policy_audit_operation_has_a_hebrew_label(world):
    from researchmanager import i18n

    set_policy(world.session, "workspace", None, 1, 1)
    set_policy(world.session, "workspace", None, 2, 2)
    clear_policy(world.session, "workspace")
    for row in audit_rows(world.session):
        label = i18n.t(f"audit.op.{row['operation']}")
        assert any("֐" <= ch <= "׿" for ch in label)


def test_writing_the_same_values_again_changes_nothing_and_audits_nothing(world):
    world.set("task", world.task_id, 4, 6, True)
    before_row = tuple(policy_rows(world.session)[0])
    world.set("task", world.task_id, 4, 6, True)
    assert tuple(policy_rows(world.session)[0]) == before_row  # updated_at untouched too
    assert len(audit_rows(world.session)) == 1


def test_clearing_a_missing_policy_audits_nothing(world):
    assert clear_policy(world.session, "workspace") is False
    assert audit_rows(world.session) == []


def test_refused_calls_write_no_audit_rows(world):
    for call in (
        lambda: set_policy(world.session, "task", world.task_id, 400, 3),
        lambda: set_policy(world.session, "nope", None, 3, 3),
        lambda: set_policy(world.session, "task", 123456, 3, 3),
        lambda: clear_policy(world.session, "workspace", 5),
    ):
        with pytest.raises(ValidationError):
            call()
    assert audit_rows(world.session) == []


@pytest.mark.parametrize("phase", ["create", "update", "clear"])
def test_a_failure_midway_leaves_no_partial_state(world, monkeypatch, phase):
    if phase != "create":
        world.set("task", world.task_id, 4, 4)
    before = snapshot(world.session)

    def boom(self, *args, **kwargs):
        raise RuntimeError("forced failure while auditing")

    monkeypatch.setattr(ws.WorkspaceSession, "record", boom)
    with pytest.raises(RuntimeError):
        if phase == "clear":
            clear_policy(world.session, "task", world.task_id)
        else:
            set_policy(world.session, "task", world.task_id, 9, 9)
    monkeypatch.undo()
    assert snapshot(world.session) == before
    assert world.session.conn.in_transaction is False


def test_set_policy_runs_inside_a_caller_transaction_and_rolls_back_with_it(world):
    with pytest.raises(RuntimeError), tx(world.session.conn):
        world.set("workspace", None, 5, 5)
        assert get_policy(world.session.conn, "workspace") is not None
        raise RuntimeError("caller aborts")
    assert policy_rows(world.session) == []
    assert audit_rows(world.session) == []


# --------------------------------------------------------------------------- read-only sessions


@pytest.fixture
def ro_world(make_workspace):
    """A workspace with policies and a hierarchy, reopened read-only."""
    path = make_workspace(seed=None)
    rw = ws.open_workspace(path, read_only=False, actor="בודק")
    w = World(rw)
    w.set("workspace", None, 10, 10)
    w.set("project", w.child_id, 6, 6)
    w.set("work_type", w.type_id, 4, 4, True)
    ids = (w.task_id, w.leaf_id, w.type_id, w.child_id)
    rw.close()
    session = ws.open_workspace(path, read_only=True, actor="בודק")
    yield session, ids
    session.close()


def test_read_only_sessions_refuse_every_policy_mutation_and_write_nothing(ro_world):
    session, (task_id, leaf_id, type_id, _child) = ro_world
    before = snapshot(session)
    audit_total = session.conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0]
    for call in (
        lambda: set_policy(session, "task", task_id, 3, 3),
        lambda: set_policy(session, "workspace", None, 1, 1),
        lambda: clear_policy(session, "workspace"),
        lambda: clear_policy(session, "work_type", type_id),
        lambda: set_policy(session, "task", task_id, 9999, 3),  # read-only wins over validation
        lambda: set_policy(session, "bogus", 1, 3, 3),
    ):
        with pytest.raises(ReadOnlyWorkspace):
            call()
    assert snapshot(session) == before
    assert session.conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0] == audit_total


def test_every_read_works_on_a_read_only_session(ro_world):
    session, (task_id, leaf_id, type_id, child_id) = ro_world
    conn = session.conn
    assert get_policy(conn, "workspace").policy == Policy(10, 10)
    assert len(list_policies(conn)) == 3
    assert effective_policy(conn, task_id=task_id).source is PolicySource.WORK_TYPE
    assert effective_policy(conn, project_id=leaf_id).source_id == type_id
    assert effective_policy(conn, project_id=child_id).source_id == child_id
    assert effective_policy(conn).source is PolicySource.WORKSPACE
    assert PolicyBook.load(conn).resolve(task_id=task_id, project_id=leaf_id, work_type_id=type_id).policy == Policy(4, 4, True)


# --------------------------------------------------------------------------- the database owns these invariants too


@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO deadline_policy (scope, scope_id, approaching_days, extended_days, created_at, updated_at)"
        " VALUES ('task', 1, -1, 3, 'x', 'x')",
        "INSERT INTO deadline_policy (scope, scope_id, approaching_days, extended_days, created_at, updated_at)"
        " VALUES ('task', 1, 3, -1, 'x', 'x')",
        "INSERT INTO deadline_policy (scope, scope_id, suppress_alerts, created_at, updated_at)"
        " VALUES ('task', 1, 2, 'x', 'x')",
        "INSERT INTO deadline_policy (scope, scope_id, created_at, updated_at) VALUES ('team', 1, 'x', 'x')",
        "INSERT INTO deadline_policy (scope, scope_id, created_at, updated_at) VALUES ('workspace', 1, 'x', 'x')",
        "INSERT INTO deadline_policy (scope, scope_id, created_at, updated_at) VALUES ('task', NULL, 'x', 'x')",
    ],
)
def test_the_table_itself_rejects_illegal_rows(world, sql):
    with pytest.raises(sqlite3.IntegrityError):
        world.session.conn.execute(sql)
    assert policy_rows(world.session) == []


def test_the_table_itself_allows_only_one_row_per_scope_and_item(world):
    world.set("task", world.task_id, 1, 1)
    world.set("workspace", None, 1, 1)
    conn = world.session.conn
    insert = "INSERT INTO deadline_policy (scope, scope_id, created_at, updated_at) VALUES (?, ?, 'x', 'x')"
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(insert, ("task", world.task_id))
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(insert, ("workspace", None))  # NULL scope_id must not slip past the unique index
    conn.execute(insert, ("task", world.task_id + 1))  # a different item is fine
    conn.execute("DELETE FROM deadline_policy WHERE scope_id = ?", (world.task_id + 1,))


# --------------------------------------------------------------------------- precedence matrix


def configure(world: World, *, task: bool, wtype: bool, chain: bool, workspace: bool) -> None:
    if task:
        world.set("task", world.task_id, 1, 1)
    if wtype:
        world.set("work_type", world.type_id, 2, 2)
    if chain:  # both the middle project and the root: the nearest ancestor of the leaf is the middle one
        world.set("project", world.child_id, 3, 3)
        world.set("project", world.root_id, 6, 6)
    if workspace:
        world.set("workspace", None, 4, 4)


def expected_source(*, task: bool, wtype: bool, chain: bool, workspace: bool, world: World):
    if task:
        return PolicySource.TASK, world.task_id, 1
    if wtype:
        return PolicySource.WORK_TYPE, world.type_id, 2
    if chain:
        return PolicySource.PROJECT, world.child_id, 3
    if workspace:
        return PolicySource.WORKSPACE, None, 4
    return PolicySource.BUILTIN, None, DEFAULT_POLICY.approaching_days


@pytest.mark.parametrize("combo", list(itertools.product([False, True], repeat=4)), ids=lambda c: "".join("1" if x else "0" for x in c))
def test_every_precedence_combination_task_type_chain_workspace_builtin(world, combo):
    flags = dict(zip(("task", "wtype", "chain", "workspace"), combo, strict=True))
    configure(world, **flags)
    source, source_id, days = expected_source(**flags, world=world)

    resolved = effective_policy(world.session.conn, task_id=world.task_id)
    assert (resolved.source, resolved.source_id, resolved.policy.approaching_days) == (source, source_id, days)
    assert resolved.policy.extended_days == days

    book = PolicyBook.load(world.session.conn)
    again = book.resolve(task_id=world.task_id, project_id=world.leaf_id, work_type_id=world.type_id)
    assert again == resolved  # the bulk path and the per-call path always agree


def test_nearest_ancestor_wins_in_every_combination_of_chain_policies(world):
    ids = {"G": world.leaf_id, "C": world.child_id, "R": world.root_id}
    values = {"G": 1, "C": 2, "R": 3}
    order = ["G", "C", "R"]  # nearest first when resolving for the leaf project
    for size in range(1, 4):
        for subset in itertools.combinations(order, size):
            for existing in policy_rows(world.session):
                clear_policy(world.session, existing["scope"], existing["scope_id"])
            for name in subset:
                world.set("project", ids[name], values[name], values[name])
            # the task of the leaf has a type but no type policy, so the chain decides
            nearest = subset[0]
            resolved = effective_policy(world.session.conn, task_id=world.task_id)
            assert (resolved.source, resolved.source_id) == (PolicySource.PROJECT, ids[nearest]), subset
            assert resolved.policy.approaching_days == values[nearest]
            # resolving for the middle project starts at the middle project
            expected = [n for n in subset if n in ("C", "R")]
            mid = effective_policy(world.session.conn, project_id=world.child_id)
            if expected:
                assert mid.source_id == ids[expected[0]], subset
            else:
                assert mid.source is PolicySource.BUILTIN, subset


def test_a_policy_is_a_full_row_so_a_default_valued_task_policy_still_wins(world):
    world.set("workspace", None, 30, 30, True)
    world.set("task", world.task_id, 3, 3, False)
    resolved = effective_policy(world.session.conn, task_id=world.task_id)
    assert resolved.source is PolicySource.TASK and resolved.policy == DEFAULT_POLICY


def test_suppress_alerts_travels_with_the_winning_policy_only(world):
    world.set("workspace", None, 3, 3, True)
    world.set("work_type", world.type_id, 3, 3, False)
    assert effective_policy(world.session.conn, task_id=world.task_id).policy.suppress_alerts is False
    clear_policy(world.session, "work_type", world.type_id)
    assert effective_policy(world.session.conn, task_id=world.task_id).policy.suppress_alerts is True


def test_effective_policy_drives_the_status_engine_end_to_end(world):
    world.set("work_type", world.type_id, 10, 1)
    resolved = effective_policy(world.session.conn, task_id=world.task_id)
    inp = DeadlineInput(state="in_progress", current_due="2026-12-19")
    assert dl.deadline_status(inp, "2026-12-09", resolved.policy).status is dl.DeadlineStatus.APPROACHING
    assert dl.deadline_status(inp, "2026-12-09").status is dl.DeadlineStatus.NORMAL
    assert dl.deadline_status(inp, "2026-12-22", resolved.policy).status is dl.DeadlineStatus.EXTENDED_DELAY


# --------------------------------------------------------------------------- how effective_policy picks its targets


def test_with_no_ids_the_workspace_or_builtin_policy_applies(world):
    assert effective_policy(world.session.conn) == dl.ResolvedPolicy(DEFAULT_POLICY, PolicySource.BUILTIN, None)
    world.set("workspace", None, 9, 9)
    resolved = effective_policy(world.session.conn)
    assert (resolved.source, resolved.policy.approaching_days) == (PolicySource.WORKSPACE, 9)


def test_a_task_takes_its_project_and_type_from_its_own_row(world):
    world.set("work_type", world.other_type_id, 1, 1)
    world.set("project", world.leaf_id, 2, 2)
    assert effective_policy(world.session.conn, task_id=world.task_id).source is PolicySource.PROJECT
    world.set("work_type", world.type_id, 3, 3)
    assert effective_policy(world.session.conn, task_id=world.task_id).source is PolicySource.WORK_TYPE


def test_explicit_project_and_type_override_what_the_task_row_says(world):
    world.set("work_type", world.type_id, 1, 1)
    world.set("work_type", world.other_type_id, 2, 2)
    world.set("project", world.root_id, 3, 3)
    conn = world.session.conn
    assert effective_policy(conn, task_id=world.task_id).source_id == world.type_id
    assert effective_policy(conn, task_id=world.task_id, work_type_id=world.other_type_id).source_id == world.other_type_id
    clear_policy(world.session, "work_type", world.type_id)
    clear_policy(world.session, "work_type", world.other_type_id)
    assert effective_policy(conn, task_id=world.task_id, project_id=world.root_id).source_id == world.root_id


def test_a_project_alone_uses_its_own_work_type_and_a_task_without_a_type_does_not_borrow_it(world):
    world.set("work_type", world.type_id, 2, 2)  # the leaf project has this type
    conn = world.session.conn
    assert effective_policy(conn, project_id=world.leaf_id).source is PolicySource.WORK_TYPE
    assert effective_policy(conn, project_id=world.child_id).source is PolicySource.BUILTIN  # child has no type
    untyped = add_task(world.session, "משימה ללא סוג", world.leaf_id)
    resolved = effective_policy(conn, task_id=untyped)
    assert resolved.source is PolicySource.BUILTIN  # the project's type is not the task's type


def test_a_work_type_alone_and_a_task_without_a_project(world):
    world.set("work_type", world.type_id, 2, 2)
    world.set("workspace", None, 5, 5)
    conn = world.session.conn
    assert effective_policy(conn, work_type_id=world.type_id).source_id == world.type_id
    assert effective_policy(conn, work_type_id=world.other_type_id).source is PolicySource.WORKSPACE
    loose = add_task(world.session, "משימה ללא פרויקט")
    assert effective_policy(conn, task_id=loose).source is PolicySource.WORKSPACE


def test_the_source_id_of_an_inherited_project_policy_is_the_ancestor_not_the_asked_project(world):
    world.set("project", world.root_id, 6, 6)
    resolved = effective_policy(world.session.conn, project_id=world.leaf_id)
    assert (resolved.source, resolved.source_id) == (PolicySource.PROJECT, world.root_id)


@pytest.mark.parametrize("kwargs", [{"task_id": 999_999}, {"project_id": 999_999}, {"work_type_id": 999_999}])
def test_unknown_ids_are_refused(world, kwargs):
    with pytest.raises(ValidationError) as exc:
        effective_policy(world.session.conn, **kwargs)
    assert exc.value.code == "entity_not_found"


@pytest.mark.parametrize("bad", ["1", True, 1.5, [1]])
@pytest.mark.parametrize("name", ["task_id", "project_id", "work_type_id"])
def test_ids_of_the_wrong_type_are_refused(world, name, bad):
    with pytest.raises(ValidationError) as exc:
        effective_policy(world.session.conn, **{name: bad})
    assert exc.value.code == "invalid_value" and exc.value.params["field"] == name


def test_the_bulk_book_ignores_unknown_ids_and_needs_no_lookups(world):
    world.set("workspace", None, 5, 5)
    book = PolicyBook.load(world.session.conn)
    resolved = book.resolve(task_id=424242, project_id=424243, work_type_id=424244)
    assert resolved.source is PolicySource.WORKSPACE
    assert book.resolve() == resolved


# --------------------------------------------------------------------------- deep chains and corrupted hierarchies


def make_chain(session, depth: int) -> list[int]:
    """A straight parent chain ``ids[0]`` (root) ... ``ids[-1]`` (leaf), inserted with raw SQL for speed."""
    ids: list[int] = []
    stamp = store.now()
    with tx(session.conn):
        parent = None
        for level in range(depth):
            cur = session.conn.execute(
                "INSERT INTO project (uid, parent_id, name, name_norm, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (f"chain{level}", parent, f"רמה {level}", f"רמה {level}", stamp, stamp),
            )
            parent = int(cur.lastrowid or 0)
            ids.append(parent)
    return ids


@pytest.mark.parametrize("policy_on", ["root", "middle", "nowhere"])
def test_deep_project_chains_resolve_nearest_first(bare_session, policy_on):
    ids = make_chain(bare_session, 1500)
    target = {"root": ids[0], "middle": ids[700], "nowhere": None}[policy_on]
    if target is not None:
        set_policy(bare_session, "project", target, 11, 12)
    resolved = effective_policy(bare_session.conn, project_id=ids[-1])
    if target is None:
        assert resolved.source is PolicySource.BUILTIN
    else:
        assert (resolved.source, resolved.source_id) == (PolicySource.PROJECT, target)
    book = PolicyBook.load(bare_session.conn)
    assert book.resolve(project_id=ids[-1]) == resolved


def test_a_policy_on_a_nearer_ancestor_beats_the_root_in_a_deep_chain(bare_session):
    ids = make_chain(bare_session, 400)
    set_policy(bare_session, "project", ids[0], 1, 1)
    set_policy(bare_session, "project", ids[399 - 5], 2, 2)
    resolved = effective_policy(bare_session.conn, project_id=ids[-1])
    assert resolved.source_id == ids[394] and resolved.policy.approaching_days == 2


def bound_vm_steps(conn: sqlite3.Connection, budget: int = 200_000) -> None:
    """Abort any statement once the connection has burned ``budget`` VM steps: a hang becomes a test failure."""
    used = {"n": 0}

    def handler() -> int:
        used["n"] += 1
        return 1 if used["n"] > budget else 0

    conn.set_progress_handler(handler, 1)


class _BoundedParents(dict):
    """Parent map that fails the test after too many lookups: the in-memory walk runs no SQL, so the VM-step
    guard cannot interrupt it and a missing cycle guard would otherwise hang the suite."""

    lookups = 0

    def get(self, key, default=None):
        type(self).lookups += 1
        assert type(self).lookups < 10_000, "runaway parent walk: the cycle guard is missing"
        return super().get(key, default)


def bounded_book(conn: sqlite3.Connection) -> PolicyBook:
    book = PolicyBook.load(conn)
    _BoundedParents.lookups = 0
    book._parents = _BoundedParents(book._parents)
    return book


@pytest.fixture
def corrupted(bare_session):
    """Projects whose parents form loops (bypassing the cycle trigger, as a damaged file could)."""
    s = bare_session
    a, b, c = (add_project(s, f"לולאה {i}") for i in range(3))
    tail = add_project(s, "זנב")
    s.conn.execute("DROP TRIGGER project_no_cycle")
    s.conn.execute("UPDATE project SET parent_id = ? WHERE id = ?", (b, a))  # a -> b -> c -> a
    s.conn.execute("UPDATE project SET parent_id = ? WHERE id = ?", (c, b))
    s.conn.execute("UPDATE project SET parent_id = ? WHERE id = ?", (a, c))
    s.conn.execute("UPDATE project SET parent_id = ? WHERE id = ?", (a, tail))  # tail hangs off the loop
    selfish = add_project(s, "עצמי")
    s.conn.execute("UPDATE project SET parent_id = ? WHERE id = ?", (selfish, selfish))
    bound_vm_steps(s.conn)
    yield s, {"a": a, "b": b, "c": c, "tail": tail, "self": selfish}
    s.conn.set_progress_handler(None, 0)


def test_a_corrupted_parent_loop_cannot_hang_effective_policy(corrupted):
    session, p = corrupted
    for name in ("a", "b", "c", "tail", "self"):
        resolved = effective_policy(session.conn, project_id=p[name])
        assert resolved.source is PolicySource.BUILTIN, name
    set_policy(session, "workspace", None, 8, 8)
    assert effective_policy(session.conn, project_id=p["tail"]).source is PolicySource.WORKSPACE


def test_a_policy_inside_a_corrupted_loop_is_still_found_exactly_once(corrupted):
    session, p = corrupted
    set_policy(session, "project", p["c"], 9, 9)
    for name in ("a", "b", "c", "tail"):
        resolved = effective_policy(session.conn, project_id=p[name])
        assert (resolved.source, resolved.source_id) == (PolicySource.PROJECT, p["c"]), name
    # the nearest match still wins inside the loop
    set_policy(session, "project", p["a"], 4, 4)
    assert effective_policy(session.conn, project_id=p["a"]).source_id == p["a"]
    assert effective_policy(session.conn, project_id=p["tail"]).source_id == p["a"]  # tail -> a first
    assert effective_policy(session.conn, project_id=p["b"]).source_id == p["c"]  # b -> c first


def test_a_self_parented_project_and_the_bulk_book_survive_corruption(corrupted):
    session, p = corrupted
    set_policy(session, "project", p["self"], 5, 5)
    assert effective_policy(session.conn, project_id=p["self"]).source_id == p["self"]
    book = bounded_book(session.conn)
    for name in ("a", "b", "c", "tail", "self"):
        assert book.resolve(project_id=p[name]) == effective_policy(session.conn, project_id=p[name])


def test_a_task_in_a_corrupted_project_resolves_too(corrupted):
    session, p = corrupted
    task_id = add_task(session, "משימה בלולאה", p["tail"])
    assert effective_policy(session.conn, task_id=task_id).source is PolicySource.BUILTIN
    assert bounded_book(session.conn).resolve(task_id=task_id, project_id=p["tail"]).source is PolicySource.BUILTIN


def test_the_bulk_book_cannot_hang_on_a_loop_with_no_policy_anywhere(corrupted):
    session, p = corrupted
    book = bounded_book(session.conn)
    for name in ("a", "b", "c", "tail", "self"):
        assert book.resolve(project_id=p[name]).source is PolicySource.BUILTIN, name
    assert _BoundedParents.lookups < 100  # a handful of steps, not a runaway


# --------------------------------------------------------------------------- orphans and real rows


def test_clearing_works_for_a_deleted_item_and_a_new_item_never_inherits_its_row(world):
    doomed = add_task(world.session, "משימה למחיקה", world.leaf_id)
    world.set("task", doomed, 1, 1)
    world.session.conn.execute("DELETE FROM task WHERE id = ?", (doomed,))
    successor = add_task(world.session, "משימה חדשה", world.leaf_id)
    assert successor != doomed  # ids are AUTOINCREMENT, never reused
    assert effective_policy(world.session.conn, task_id=successor).source is PolicySource.BUILTIN
    assert get_policy(world.session.conn, "task", doomed) is not None  # the orphan is still listed
    assert clear_policy(world.session, "task", doomed) is True
    assert get_policy(world.session.conn, "task", doomed) is None
    assert audit_rows(world.session)[-1]["operation"] == "deadline_policy_cleared"


def test_deadline_input_from_a_real_task_row_through_the_policy_to_a_status(world):
    task_id = add_task(
        world.session,
        "משימה עם מועד",
        world.leaf_id,
        world.type_id,
        state="blocked",
        baseline_due="2026-12-01",
        current_due="2026-12-05",
        forecast_finish="2026-12-08",
    )
    world.set("work_type", world.type_id, 2, 10)
    conn = world.session.conn
    row = store.require(conn, "task", task_id)
    result = dl.deadline_status(DeadlineInput.from_row(row), "2026-12-09", effective_policy(conn, task_id=task_id).policy)
    assert result.status is dl.DeadlineStatus.OVERDUE  # 4 days past, extended threshold is 10 for this type
    assert result.blocked and result.at_risk and result.delayed and result.schedule_changed
    assert (result.remaining_days, result.approved_deviation_days, result.forecast_deviation_days) == (-4, 4, 3)

    store.set_archived(world.session, "task", task_id, True, kind="task")
    archived = dl.deadline_status(DeadlineInput.from_row(store.require(conn, "task", task_id)), "2026-12-09")
    assert archived.status is dl.DeadlineStatus.INACTIVE and archived.alerts_suppressed and not archived.blocked


# --------------------------------------------------------------------------- ids that no SQLite row can have

SQLITE_MAX, SQLITE_MIN = 2**63 - 1, -(2**63)
TOO_WIDE = [2**63, 2**64, 10**30, SQLITE_MIN - 1, -(10**30)]


@pytest.mark.parametrize("huge", TOO_WIDE)
@pytest.mark.parametrize("scope", ["project", "work_type", "task"])
def test_an_id_wider_than_sqlite_integers_is_a_missing_item_everywhere(world, scope, huge):
    conn, session = world.session.conn, world.session
    before = snapshot(session)
    with pytest.raises(ValidationError) as exc:
        set_policy(session, scope, huge, 3, 3)
    assert exc.value.code == "entity_not_found" and exc.value.params == {"entity": scope, "id": huge}
    assert get_policy(conn, scope, huge) is None  # no row can have it, like any other missing id
    assert clear_policy(session, scope, huge) is False
    kwargs = {"task": "task_id", "project": "project_id", "work_type": "work_type_id"}[scope]
    with pytest.raises(ValidationError) as exc:
        effective_policy(conn, **{kwargs: huge})
    assert exc.value.code == "entity_not_found"
    assert snapshot(session) == before and session.conn.in_transaction is False


@pytest.mark.parametrize("edge", [SQLITE_MAX, SQLITE_MIN])
def test_the_extreme_ids_that_do_fit_are_ordinary_missing_ids(world, edge):
    with pytest.raises(ValidationError) as exc:
        set_policy(world.session, "task", edge, 3, 3)
    assert exc.value.code == "entity_not_found"
    assert get_policy(world.session.conn, "task", edge) is None
    assert clear_policy(world.session, "task", edge) is False
    with pytest.raises(ValidationError):
        effective_policy(world.session.conn, task_id=edge)


@pytest.mark.parametrize("huge", TOO_WIDE)
def test_the_bulk_book_takes_wide_ids_as_given_and_refuses_to_look_one_up(world, huge):
    world.set("workspace", None, 5, 5)
    book = PolicyBook.load(world.session.conn)
    assert book.resolve(task_id=huge, project_id=huge, work_type_id=huge).source is PolicySource.WORKSPACE
    for kwargs in ({"task_id": huge}, {"project_id": huge}, {"task_id": huge, "project_id": 1}):
        with pytest.raises(ValidationError) as exc:
            book.resolve(**kwargs)
        assert exc.value.code == "entity_not_found"


# --------------------------------------------------------------------------- the bulk book agrees with effective_policy


def both(world, **kwargs):
    """``effective_policy`` and the book for the same arguments; they must be equal."""
    live = effective_policy(world.session.conn, **kwargs)
    assert PolicyBook.load(world.session.conn).resolve(**kwargs) == live, kwargs
    return live


def test_a_project_alone_resolves_through_its_own_work_type_in_the_book_too(world):
    world.set("work_type", world.type_id, 9, 9)
    resolved = both(world, project_id=world.leaf_id)
    assert (resolved.source, resolved.source_id) == (PolicySource.WORK_TYPE, world.type_id)
    assert both(world, project_id=world.child_id).source is PolicySource.BUILTIN  # this project has no type


def test_a_task_alone_resolves_through_its_own_project_and_type_in_the_book_too(world):
    world.set("project", world.root_id, 4, 4)
    assert both(world, task_id=world.task_id).source_id == world.root_id  # via the project chain
    world.set("work_type", world.type_id, 5, 5)
    assert both(world, task_id=world.task_id).source is PolicySource.WORK_TYPE
    world.set("task", world.task_id, 6, 6)
    assert both(world, task_id=world.task_id).source is PolicySource.TASK


def test_the_book_applies_explicit_overrides_exactly_like_effective_policy(world):
    world.set("work_type", world.type_id, 1, 1)
    world.set("work_type", world.other_type_id, 2, 2)
    world.set("project", world.root_id, 3, 3)
    assert both(world, task_id=world.task_id).source_id == world.type_id
    assert both(world, task_id=world.task_id, work_type_id=world.other_type_id).source_id == world.other_type_id
    clear_policy(world.session, "work_type", world.type_id)
    clear_policy(world.session, "work_type", world.other_type_id)
    assert both(world, task_id=world.task_id, project_id=world.root_id).source_id == world.root_id
    assert both(world, project_id=world.child_id, work_type_id=world.type_id).source_id == world.root_id


def test_a_task_without_a_type_or_a_project_does_not_borrow_in_the_book_either(world):
    world.set("work_type", world.type_id, 2, 2)
    world.set("workspace", None, 5, 5)
    untyped = add_task(world.session, "משימה ללא סוג", world.leaf_id)  # the leaf project has a type, the task not
    assert both(world, task_id=untyped).source is PolicySource.WORKSPACE  # not the leaf project's type policy
    loose = add_task(world.session, "משימה ללא פרויקט")
    assert both(world, task_id=loose).source is PolicySource.WORKSPACE


def test_the_book_with_no_arguments_gives_the_workspace_or_builtin_policy(world):
    assert both(world).source is PolicySource.BUILTIN
    world.set("workspace", None, 7, 8)
    assert both(world).policy == Policy(7, 8)


def test_the_book_refuses_a_lookup_it_cannot_answer_instead_of_resolving_without_it(world):
    book = PolicyBook.load(world.session.conn)
    for kwargs in (
        {"task_id": 424242},  # the task row is needed for its project and type
        {"task_id": 424242, "project_id": world.leaf_id},  # still needs the task's own type
        {"task_id": 424242, "work_type_id": world.type_id},  # still needs the task's own project
        {"project_id": 424243},  # the project row is needed for its work type
    ):
        with pytest.raises(ValidationError) as exc:
            book.resolve(**kwargs)
        assert exc.value.code == "entity_not_found", kwargs
    # nothing left to look up: every id is taken as given, known or not
    assert book.resolve(task_id=424242, project_id=world.leaf_id, work_type_id=world.type_id).source is (
        PolicySource.BUILTIN
    )
    assert book.resolve(project_id=424243, work_type_id=world.type_id).source is PolicySource.BUILTIN


def test_a_snapshot_does_not_know_items_created_after_it_and_reloading_fixes_that(world):
    world.set("project", world.leaf_id, 4, 4)
    book = PolicyBook.load(world.session.conn)
    newer = add_task(world.session, "משימה חדשה", world.leaf_id)
    with pytest.raises(ValidationError) as exc:
        book.resolve(task_id=newer)
    assert exc.value.code == "entity_not_found" and exc.value.params["id"] == newer
    assert PolicyBook.load(world.session.conn).resolve(task_id=newer) == effective_policy(
        world.session.conn, task_id=newer
    )


@pytest.mark.parametrize("bad", ["1", True, 1.5, [1]])
@pytest.mark.parametrize("name", ["task_id", "project_id", "work_type_id"])
def test_the_book_refuses_ids_of_the_wrong_type_like_effective_policy(world, name, bad):
    book = PolicyBook.load(world.session.conn)
    with pytest.raises(ValidationError) as exc:
        book.resolve(**{name: bad})
    assert exc.value.code == "invalid_value" and exc.value.params["field"] == name


def test_the_book_reads_only_and_works_on_a_read_only_session(ro_world):
    session, (task_id, leaf_id, type_id, child_id) = ro_world
    changes = session.conn.total_changes
    book = PolicyBook.load(session.conn)
    for kwargs in ({"task_id": task_id}, {"project_id": leaf_id}, {"project_id": child_id}, {}):
        assert book.resolve(**kwargs) == effective_policy(session.conn, **kwargs)
    assert session.conn.total_changes == changes and session.conn.in_transaction is False


# --------------------------------------------------------------------------- a status engine fed the wrong object


def test_effective_policy_must_be_unwrapped_before_it_reaches_the_engine(world):
    resolved = effective_policy(world.session.conn, task_id=world.task_id)
    item = DeadlineInput("completed", current_due="2026-12-01", actual_finish="2026-12-05")
    with pytest.raises(ValidationError) as exc:
        dl.deadline_status(item, "2026-12-09", resolved)  # type: ignore[arg-type]
    assert exc.value.code == "invalid_value" and exc.value.params["field"] == "policy"
    assert dl.deadline_status(item, "2026-12-09", resolved.policy).status is dl.DeadlineStatus.COMPLETED_LATE


# --------------------------------------------------------------------------- orphaned policy rows


def make_orphans(world) -> dict[str, int]:
    """One live and one deleted item per kind, each with a policy; returns the ids of the deleted ones."""
    session, conn = world.session, world.session.conn
    doomed = {
        "task": add_task(session, "משימה למחיקה", world.leaf_id),
        "project": add_project(session, "פרויקט למחיקה"),
        "work_type": add_type(session, "סוג למחיקה"),
    }
    for scope, item_id in doomed.items():
        world.set(scope, item_id, 1, 1)
    world.set("task", world.task_id, 2, 2)  # live ones stay
    world.set("project", world.leaf_id, 2, 2)
    world.set("work_type", world.type_id, 2, 2)
    world.set("workspace", None, 2, 2)
    conn.execute("DELETE FROM task WHERE id = ?", (doomed["task"],))
    conn.execute("DELETE FROM project WHERE id = ?", (doomed["project"],))
    conn.execute("DELETE FROM work_type WHERE id = ?", (doomed["work_type"],))
    return doomed


def test_orphans_are_found_for_every_kind_and_nothing_else(world):
    assert find_orphan_policies(world.session.conn) == []
    doomed = make_orphans(world)
    found = find_orphan_policies(world.session.conn)
    assert sorted((r.scope, r.scope_id) for r in found) == sorted(doomed.items())
    assert all(r.policy == Policy(1, 1) and r.row_id for r in found)
    assert len(list_policies(world.session.conn)) == 7  # three orphans, three live items, the workspace


def test_purging_orphans_removes_exactly_them_audits_each_and_is_idempotent(world):
    doomed = make_orphans(world)
    before_rows = {(r.scope, r.scope_id) for r in list_policies(world.session.conn)} - set(doomed.items())
    audits = len(audit_rows(world.session))
    assert purge_orphan_policies(world.session, reason="תחזוקה") == 3
    assert {(r.scope, r.scope_id) for r in list_policies(world.session.conn)} == before_rows
    rows = audit_rows(world.session)[audits:]
    assert [r["operation"] for r in rows] == ["deadline_policy_cleared"] * 3
    assert all(r["reason"] == "תחזוקה" for r in rows)
    assert {json.loads(r["changes_json"])["scope_id"][0] for r in rows} == set(doomed.values())
    assert purge_orphan_policies(world.session) == 0
    assert len(audit_rows(world.session)) == audits + 3  # the second run audits nothing


def test_policies_of_archived_items_are_not_orphans(world):
    world.set("task", world.task_id, 2, 2)
    world.set("project", world.root_id, 3, 3)
    store.set_archived(world.session, "task", world.task_id, True, kind="task")
    store.set_archived(world.session, "project", world.root_id, True, kind="project")
    assert find_orphan_policies(world.session.conn) == []
    assert purge_orphan_policies(world.session) == 0
    assert len(list_policies(world.session.conn)) == 2


def test_a_row_hand_written_for_an_id_that_never_existed_is_an_orphan_too(world):
    world.session.conn.execute(
        "INSERT INTO deadline_policy (scope, scope_id, created_at, updated_at) VALUES ('task', 777777, 'x', 'x')"
    )
    assert [(r.scope, r.scope_id) for r in find_orphan_policies(world.session.conn)] == [("task", 777777)]
    assert purge_orphan_policies(world.session) == 1


def test_purging_orphans_is_all_or_nothing(world, monkeypatch):
    make_orphans(world)
    before = snapshot(world.session)
    calls = {"n": 0}
    real_record = ws.WorkspaceSession.record

    def second_one_fails(self, *args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("forced failure while auditing the second removal")
        return real_record(self, *args, **kwargs)

    monkeypatch.setattr(ws.WorkspaceSession, "record", second_one_fails)
    with pytest.raises(RuntimeError):
        purge_orphan_policies(world.session)
    monkeypatch.undo()
    assert calls["n"] == 2 and snapshot(world.session) == before
    assert world.session.conn.in_transaction is False
    assert purge_orphan_policies(world.session) == 3  # and a retry works


def test_orphan_search_works_read_only_and_purging_is_refused(ro_world):
    session, _ids = ro_world
    changes = session.conn.total_changes
    assert find_orphan_policies(session.conn) == []
    with pytest.raises(ReadOnlyWorkspace):
        purge_orphan_policies(session)
    assert session.conn.total_changes == changes and session.conn.in_transaction is False


def test_purging_runs_inside_a_caller_transaction_and_rolls_back_with_it(world):
    make_orphans(world)
    before = snapshot(world.session)
    with pytest.raises(RuntimeError), tx(world.session.conn):
        assert purge_orphan_policies(world.session) == 3
        raise RuntimeError("caller aborts")
    assert snapshot(world.session) == before


# --------------------------------------------------------------------------- values a damaged file can hold


def test_a_stored_threshold_above_the_writable_range_loads_and_reports_itself_as_out_of_range(world):
    world.session.conn.execute(
        "INSERT INTO deadline_policy (scope, scope_id, approaching_days, extended_days, created_at, updated_at)"
        " VALUES ('workspace', NULL, 400, 3, 'x', 'x')"
    )
    resolved = effective_policy(world.session.conn)
    assert resolved.policy == Policy(400, 3) and resolved.policy.in_writable_range is False
    with pytest.raises(ValidationError):
        set_policy(world.session, "workspace", None, 400, 3)  # the app will not write it back unchanged
    set_policy(world.session, "workspace", None, 365, 3)
    assert effective_policy(world.session.conn).policy.in_writable_range is True
