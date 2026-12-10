"""Builders and probes for the workflow RUNTIME tests (plain module, imported by name).

``build_linear8`` is a deliberately plain, generic process: eight stages in a line (``s1``..``s8``), ONE optional stage
(``s4``), a skip around it (``s3`` -> ``s5``), two rework loops (``s7`` -> ``s5`` and ``s7`` -> ``s2``), a reopen edge
(``s8`` -> ``s7``), a branch (``s5`` -> ``s8``), approval gates with and without ``allow_override``, a checklist gate,
a derived deliverable gate, an ENTRY gate, required fields, step templates (one stage demands its steps done) and
deliverables. Nothing in it is experiment- or lifecycle-specific, which is the point: the engine is generic.

Everything is built through the public services (``workflow_defs``, ``worktypes``, ``tasks`` rows through ``store``);
the Hebrew texts are TEST DATA. The ``Spec`` returned names every id a test needs (stages, transitions, gates,
deliverables, fields) for the FIRST published version; ``publish_next`` builds later versions from it.
"""

from __future__ import annotations

import hashlib
import itertools
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from researchmanager.core import steps as steps_svc
from researchmanager.core import store
from researchmanager.core import workspace as ws
from researchmanager.core import workflow as wf
from researchmanager.core import workflow_defs as wd
from researchmanager.core import worktypes as wt
from researchmanager.errors import ValidationError
from researchmanager.i18n import t

SEQ = ("s1", "s2", "s3", "s4", "s5", "s6", "s7", "s8")
OPTIONAL = "s4"
_counter = itertools.count(1)


def unique(prefix: str) -> str:
    return f"{prefix} {next(_counter)}"


# ------------------------------------------------------------------------------------------------ the definition


@dataclass
class Spec:
    """A published linear 8-stage definition plus a work type with the fields its stages require."""

    definition_id: int
    version_id: int
    work_type_id: int
    stages: dict[str, int] = field(default_factory=dict)  # stage_key -> stage_def id (version 1)
    transitions: dict[str, int] = field(default_factory=dict)  # "s1>s2" -> transition_def id (version 1)
    gates: dict[str, int] = field(default_factory=dict)  # short name -> gate_def id (version 1)
    deliverables: dict[str, int] = field(default_factory=dict)  # short name -> deliverable_def id (version 1)
    fields: dict[str, int] = field(default_factory=dict)  # short name -> field_definition id

    def tr(self, source: str, target: str) -> int:
        return self.transitions[f"{source}>{target}"]


def build_linear8(session, name: str | None = None, *, publish: bool = True, work_type: bool = True) -> Spec:
    """The shared test process (see the module docstring). Published unless ``publish=False``."""
    name = name or unique("תהליך שמונה שלבים")
    definition_id = wd.create_definition(session, name, "תהליך לבדיקות מנוע")
    version_id = wd.ensure_draft(session, definition_id)
    work_type_id = wt.create_work_type(session, unique("סוג עבודה"), applies_task=True, applies_project=True)
    spec = Spec(definition_id, version_id, work_type_id)
    titles = ("הגדרה", "תכנון", "הכנות", "כיול", "ביצוע", "ניתוח", "אימות", "סיכום")
    for key, title in zip(SEQ, titles, strict=True):
        extra: dict = {}
        if key == OPTIONAL:
            extra["is_optional"] = True
        if key == "s5":
            extra["require_steps_done"] = True
        if key == "s8":
            extra["is_terminal"] = True
        if key in ("s1", "s2", "s3"):
            extra["duration_days"] = 3
        spec.stages[key] = wd.add_stage(session, version_id, title, stage_key=key, **extra)
    for left, right in itertools.pairwise(SEQ):
        spec.transitions[f"{left}>{right}"] = wd.add_transition(session, spec.stages[left], spec.stages[right], "advance")
    spec.transitions["s3>s5"] = wd.add_transition(session, spec.stages["s3"], spec.stages["s5"], "skip", label="בלי כיול")
    spec.transitions["s5>s8"] = wd.add_transition(
        session, spec.stages["s5"], spec.stages["s8"], "branch", label="הפסקה", requires_reason=True
    )
    spec.transitions["s7>s5"] = wd.add_transition(
        session, spec.stages["s7"], spec.stages["s5"], "rework", label="הרצה חוזרת", requires_reason=True
    )
    spec.transitions["s7>s2"] = wd.add_transition(session, spec.stages["s7"], spec.stages["s2"], "rework", label="תכנון מחדש")
    spec.transitions["s8>s7"] = wd.add_transition(session, spec.stages["s8"], spec.stages["s7"], "reopen")
    g = spec.gates
    g["plan_approval"] = wd.add_gate(
        session, spec.stages["s2"], "אישור תכנון", kind="approval", approver_label="ראש הצוות", allow_override=True
    )
    g["equipment"] = wd.add_gate(session, spec.stages["s3"], "מוכנות הציוד", kind="checklist", allow_override=False)
    g["raw_data"] = wd.add_gate(session, spec.stages["s5"], "תוצרי הביצוע מאושרים", kind="deliverable")
    g["verify_approval"] = wd.add_gate(
        session, spec.stages["s7"], "אישור אימות", kind="approval", approver_label="בודק", allow_override=False
    )
    g["close_ready"] = wd.add_gate(
        session, spec.stages["s8"], "מוכנות לסגירה", kind="checklist", applies_on="entry", allow_override=True
    )
    d = spec.deliverables
    d["plan_doc"] = wd.add_deliverable(session, spec.stages["s2"], "מסמך תכנון", required=True)
    d["data"] = wd.add_deliverable(session, spec.stages["s5"], "נתונים גולמיים", required=True)
    d["run_log"] = wd.add_deliverable(session, spec.stages["s5"], "יומן הרצה", required=False)
    d["report"] = wd.add_deliverable(session, spec.stages["s8"], "דוח סיכום", required=True)
    for key, names in {
        "s1": ("ניסוח השאלה", "קביעת קריטריונים"),
        "s4": ("בדיקת כיול",),
        "s5": ("ביצוע המדידות", "תיעוד סטיות"),
    }.items():
        for step_name in names:
            wd.add_step_template(session, spec.stages[key], step_name)
    wd.add_step_template(session, spec.stages["s6"], "ניתוח סטטיסטי", weight=2.0)
    wd.add_step_template(session, spec.stages["s6"], "הפקת גרפים", weight=1.0)
    if work_type:
        for key, label in (("objective", "מטרה"), ("hypothesis", "השערה"), ("protocol", "גרסת פרוטוקול")):
            spec.fields[key] = wt.create_field(session, work_type_id, label, "text")
        wd.add_required_field(session, spec.stages["s1"], spec.fields["objective"])
        wd.add_required_field(session, spec.stages["s1"], spec.fields["hypothesis"])
        wd.add_required_field(session, spec.stages["s5"], spec.fields["protocol"])
    if publish:
        wd.publish_draft(session, definition_id)
    return spec


def publish_definition(session, definition_id: int, edit: Callable[[int], None] | None = None) -> int:
    """Open a draft (a clone of the published version), let ``edit(draft_version_id)`` change it, publish it."""
    draft = wd.ensure_draft(session, definition_id)
    if edit is not None:
        edit(draft)
    wd.publish_draft(session, definition_id)
    return draft


def publish_next(session, spec: Spec, edit: Callable[[int], None] | None = None) -> int:
    """``publish_definition`` for the shared eight-stage process."""
    return publish_definition(session, spec.definition_id, edit)


def stage_in(conn, version_id: int, key: str) -> int:
    return int(conn.execute("SELECT id FROM stage_def WHERE version_id = ? AND stage_key = ?", (version_id, key)).fetchone()[0])


def gate_in(conn, version_id: int, name: str) -> int:
    """The gate with this name in ``version_id`` (gate ids differ per version; names are unique in the shapes used)."""
    sql = (
        "SELECT g.id FROM gate_def g JOIN stage_def s ON s.id = g.stage_id WHERE s.version_id = ? AND g.name = ?"
    )
    return int(conn.execute(sql, (version_id, name)).fetchone()[0])


def transition_in(conn, version_id: int, source: str, target: str, kind: str | None = None) -> int:
    sql = (
        "SELECT t.id FROM transition_def t JOIN stage_def f ON f.id = t.from_stage_id "
        "JOIN stage_def g ON g.id = t.to_stage_id WHERE t.version_id = ? AND f.stage_key = ? AND g.stage_key = ? "
        "AND (? IS NULL OR t.kind = ?)"
    )
    return int(conn.execute(sql, (version_id, source, target, kind, kind)).fetchone()[0])


# ------------------------------------------------------------------------------------------------ entities


def make_task(session, spec: Spec | None = None, title: str | None = None, *, work_type_id: int | None = None) -> int:
    title = title or unique("משימה")
    type_id = work_type_id if work_type_id is not None else (spec.work_type_id if spec else None)
    return store.insert(
        session, "task", {"title": title, "title_norm": store.norm(title), "work_type_id": type_id}, kind="task"
    )


def make_project(session, spec: Spec | None = None, name: str | None = None) -> int:
    name = name or unique("פרויקט")
    return store.insert(
        session,
        "project",
        {"name": name, "name_norm": store.norm(name), "work_type_id": spec.work_type_id if spec else None},
        kind="project",
    )


def make_entity(session, kind: str, spec: Spec | None = None) -> int:
    return make_task(session, spec) if kind == "task" else make_project(session, spec)


def make_person(session, name: str | None = None, *, archived: bool = False) -> int:
    name = name or unique("אדם")
    values: dict = {"display_name": name, "name_norm": store.norm(name)}
    if archived:
        values["archived_at"] = store.now()
    return store.insert(session, "person", values, kind="person")


def fill(session, kind: str, entity_id: int, spec: Spec, *keys: str) -> None:
    """Give the entity values for the named fields of the spec (default: all three)."""
    for key in keys or tuple(spec.fields):
        wt.set_values(session, kind, entity_id, {spec.fields[key]: f"ערך {key}"})


def begin(session, spec: Spec, kind: str = "task", *, version_id: int | None = None, fields: bool = False) -> tuple[int, int]:
    """A new entity with an instance pinned to the latest published (or the given) version: (instance, entity)."""
    entity = make_entity(session, kind, spec)
    if fields:
        fill(session, kind, entity, spec)
    instance = wf.start_instance(session, kind, entity, version_id, definition_id=spec.definition_id)
    return instance, entity


# ------------------------------------------------------------------------------------------------ satisfying stages


def deliverable_id(conn, instance_id: int, name: str) -> int:
    """The deliverable instance of the LATEST visit that has a definition with this name."""
    sql = (
        "SELECT di.id FROM deliverable_instance di JOIN deliverable_def dd ON dd.id = di.deliverable_def_id "
        "JOIN stage_instance si ON si.id = di.stage_instance_id WHERE si.instance_id = ? AND dd.name = ? "
        "ORDER BY si.visit_no DESC, di.id DESC LIMIT 1"
    )
    return int(conn.execute(sql, (instance_id, name)).fetchone()[0])


def version_of(conn, instance_id: int) -> int:
    return int(conn.execute("SELECT version_id FROM workflow_instance WHERE id = ?", (instance_id,)).fetchone()[0])


def decide(session, instance_id: int, name: str, decision: str = "approved", **kw) -> int:
    """Decide the gate called ``name`` of the instance's pinned version."""
    gate = gate_in(session.conn, version_of(session.conn, instance_id), name)
    return wf.decide_gate(session, instance_id, gate, decision, **kw)


def deliver(session, instance_id: int, name: str, state: str = "accepted", **kw):
    return wf.set_deliverable_state(session, deliverable_id(session.conn, instance_id, name), state, **kw)


def finish_steps(session, task_id: int, stage_key: str) -> int:
    done = 0
    for step in steps_svc.list_steps(session.conn, task_id):
        if step.stage_key == stage_key and step.state == "open":
            steps_svc.set_step_state(session, step.id, "done")
            done += 1
    return done


def satisfy_exit(session, instance_id: int, key: str, *, entity_kind: str = "task", entity_id: int | None = None) -> None:
    """Do everything the shared definition asks of stage ``key`` before it can be left (not its entry gates)."""
    if key == "s2":
        decide(session, instance_id, "אישור תכנון")
        deliver(session, instance_id, "מסמך תכנון")
    elif key == "s3":
        decide(session, instance_id, "מוכנות הציוד", "satisfied")
    elif key == "s5":
        deliver(session, instance_id, "נתונים גולמיים")
        if entity_kind == "task" and entity_id is not None:
            finish_steps(session, entity_id, "s5")
    elif key == "s7":
        decide(session, instance_id, "אישור אימות")
    elif key == "s8":
        deliver(session, instance_id, "דוח סיכום")
        decide(session, instance_id, "מוכנות לסגירה", "satisfied")


def satisfy_move(session, instance_id: int, source: str, target: str, **kw) -> None:
    """Satisfy leaving ``source`` and entering ``target`` (the entry gate of s8 is decided on its pending visit)."""
    satisfy_exit(session, instance_id, source, **kw)
    if target == "s8":
        decide(session, instance_id, "מוכנות לסגירה", "satisfied")


def walk(
    session, spec: Spec, instance_id: int, entity: int, to: str, *, kind: str = "task", skip_optional: bool = False
) -> None:
    """Advance through the line until the instance is at ``to``, satisfying everything on the way."""
    conn = session.conn
    order = [k for k in SEQ if not (skip_optional and k == OPTIONAL)]
    while True:
        current = wf.instance_summary(conn, instance_id).current_stage.stage_key
        if current == to:
            return
        after = order[order.index(current) + 1]
        if current == "s1" and kind in ("task", "project"):
            fill_missing(session, kind, entity, spec)
        if current == "s5":
            fill_missing(session, kind, entity, spec)
        satisfy_move(session, instance_id, current, after, entity_kind=kind, entity_id=entity)
        version = version_of(conn, instance_id)
        kind_hint = "skip" if (current, after) == ("s3", "s5") else "advance"
        wf.transition(session, instance_id, transition_in(conn, version, current, after, kind_hint))


def fill_missing(session, kind: str, entity_id: int, spec: Spec) -> None:
    present = {r[0] for r in session.conn.execute(
        "SELECT field_id FROM " + ("task_field_value" if kind == "task" else "project_field_value")
        + " WHERE " + kind + "_id = ?", (entity_id,))}
    for key, field_id in spec.fields.items():
        if field_id not in present:
            wt.set_values(session, kind, entity_id, {field_id: f"ערך {key}"})


def summary_stage(conn, instance_id: int, key: str):
    summary = wf.instance_summary(conn, instance_id)
    return next(s for s in (*summary.stages, *summary.retired_stages) if s.stage_key == key)


def statuses(conn, instance_id: int) -> dict[str, str]:
    """stage_key -> status of its latest visit."""
    return {s.stage_key: s.status for s in wf.instance_summary(conn, instance_id).stages}


def visits(conn, instance_id: int, key: str) -> list[tuple[int, str]]:
    """[(visit_no, status)] of one stage, oldest first."""
    rows = conn.execute(
        "SELECT visit_no, status FROM stage_instance WHERE instance_id = ? AND stage_key = ? ORDER BY visit_no",
        (instance_id, key),
    ).fetchall()
    return [(r[0], r[1]) for r in rows]


def oracle_mismatches(conn: sqlite3.Connection) -> list[str]:
    """Where the cached project progress and the engine disagree (empty = they agree).

    The engine (``workflow.stage_progress_inputs``, pinned-version aware) is the ORACLE; ``work_progress`` is what the
    dashboards read (stored visit status + the optional flag of the stage definition the visit points at). They are
    computed by independent code, so ``work_progress.check_caches`` (which re-uses the loader) cannot see a drift.
    Every project that has an instance is compared: the figures of both loaders, and the stored columns of a project
    whose basis is the stages.
    """
    from researchmanager.core import progress, work_progress  # local: keep the helper import light

    problems: list[str] = []
    for row in conn.execute(
        "SELECT wi.id AS instance_id, wi.project_id, p.progress_basis, p.progress_pct, p.progress_den "
        "FROM workflow_instance wi JOIN project p ON p.id = wi.project_id WHERE wi.project_id IS NOT NULL"
    ).fetchall():
        engine = progress.stage_progress(wf.stage_progress_inputs(conn, row["instance_id"]))
        loader = progress.stage_progress(work_progress.load_stage_inputs(conn, row["project_id"]))
        shape = lambda r: (r.percent, r.completed, r.counted, r.skipped_excluded)  # noqa: E731
        if shape(engine) != shape(loader):
            problems.append(f"project {row['project_id']}: engine {shape(engine)} != loader {shape(loader)}")
        if row["progress_basis"] == "stages" and (row["progress_pct"], row["progress_den"]) != (
            engine.percent, engine.counted if engine.percent is not None else row["progress_den"]
        ):
            problems.append(f"project {row['project_id']}: stored {row['progress_pct']} != engine {engine.percent}")
    return problems


def unmet_kinds(option) -> list[str]:
    return [u.kind for u in option.unmet]


def option(conn, instance_id: int, source_target: str):
    """The available transition to a target stage (``"s7"``) or ``"s3>s5"``-style when several exist."""
    target = source_target.split(">")[-1]
    found = [o for o in wf.available_transitions(conn, instance_id) if o.target.stage_key == target]
    assert found, (source_target, [o.target.stage_key for o in wf.available_transitions(conn, instance_id)])
    return found[0]


# ------------------------------------------------------------------------------------------------ probes


def db_digest(conn: sqlite3.Connection) -> str:
    """A hash of EVERY row of every table (to prove that a read, or the passing of time, changed nothing)."""
    digest = hashlib.sha256()
    names = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name")]
    for name in names:
        digest.update(name.encode())
        for row in conn.execute('SELECT * FROM "' + name + '" ORDER BY 1'):  # noqa: S608 - names from sqlite_master
            digest.update(repr(tuple(row)).encode())
    return digest.hexdigest()


def file_digest(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def counts(conn: sqlite3.Connection, *tables: str) -> dict[str, int]:
    names = tables or (
        "workflow_instance", "stage_instance", "gate_decision", "deliverable_instance", "transition_event",
        "workflow_migration", "step", "audit_log",
    )
    return {n: conn.execute("SELECT COUNT(*) FROM " + n).fetchone()[0] for n in names}  # noqa: S608 - fixed names


def audit_ops(conn, entity_kind: str = "workflow_instance", entity_id: int | None = None) -> list[str]:
    rows = conn.execute(
        "SELECT operation FROM audit_log WHERE entity_kind = ? AND (? IS NULL OR entity_id = ?) ORDER BY id",
        (entity_kind, entity_id, entity_id),
    ).fetchall()
    return [r[0] for r in rows]


def event_subkinds(conn, instance_id: int) -> list[str]:
    return [e.subkind for e in wf.list_events(conn, instance_id)]


@contextmanager
def refuses(code: str) -> Iterator[pytest.ExceptionInfo]:
    """Expect a ``ValidationError`` with ``code`` whose Hebrew message formats completely."""
    with pytest.raises(ValidationError) as info:
        yield info
    assert info.value.code == code, (info.value.code, info.value.params, info.value.detail)
    message = info.value.user_message()
    assert message != t("error.unexpected"), f"{code}: message could not be formatted"
    assert "{" not in message and "}" not in message


def table_digest(conn: sqlite3.Connection, *tables: str) -> str:
    """A hash of every row of the named tables only."""
    digest = hashlib.sha256()
    for name in tables:
        digest.update(name.encode())
        for row in conn.execute('SELECT * FROM "' + name + '" ORDER BY 1'):  # noqa: S608 - names come from the tests
            digest.update(repr(tuple(row)).encode())
    return digest.hexdigest()


def open_readonly(session):
    """A read-only session on the same workspace file (the caller closes it)."""
    return ws.open_workspace(session.path, read_only=True, actor="צופה")


def publish_unchecked(session, definition_id: int) -> int:
    """Publish the draft WITHOUT ``validate_draft`` (raw SQL), to get a published version whose shape the builder
    would refuse. Used to prove the engine refuses what it cannot run. Returns the version id."""
    conn = session.conn
    draft = int(conn.execute(
        "SELECT id FROM workflow_version WHERE definition_id = ? AND status = 'draft'", (definition_id,)
    ).fetchone()[0])
    conn.execute(
        "UPDATE workflow_version SET status = 'retired' WHERE definition_id = ? AND status = 'published'", (definition_id,)
    )
    conn.execute("UPDATE workflow_version SET status = 'published', published_at = ? WHERE id = ?", (store.now(), draft))
    return draft


def build_simple(session, stages: int = 3, *, optional: tuple[int, ...] = (), name: str | None = None,
                 publish: bool = True, terminal_last: bool = True) -> tuple[int, int, list[int]]:
    """A plain advance chain ``a1..aN`` with no gates, fields, steps or deliverables.
    Returns (definition_id, version_id, [stage ids])."""
    definition_id = wd.create_definition(session, name or unique("תהליך פשוט"))
    version_id = wd.ensure_draft(session, definition_id)
    ids = [
        wd.add_stage(
            session, version_id, f"שלב {i + 1}", stage_key=f"a{i + 1}", is_optional=i in optional,
            is_terminal=terminal_last and i == stages - 1,
        )
        for i in range(stages)
    ]
    for left, right in itertools.pairwise(ids):
        wd.add_transition(session, left, right, "advance")
    if publish:
        wd.publish_draft(session, definition_id)
    return definition_id, version_id, ids
