"""Builders for workflow-definition tests (plain module, imported by name; see docs/PHASE2_CONTRACT.md section 4).

Everything is built through the public service API (``researchmanager.core.workflow_defs``): nothing here seeds
data behind the services' back, which is what proves the engine is generic. The two big shapes mirror the stage
lists in the spec (section 10 "ניהול ניסויים", section 15 lifecycle) so later tasks (runtime, seed, UI) can reuse them.
The Hebrew texts are TEST DATA, not the shipped templates.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from researchmanager.core import store
from researchmanager.core import workflow_defs as wd


@dataclass
class Built:
    """A definition built by a helper. ``version_id`` is the draft (or, once published, the published) version."""

    definition_id: int
    version_id: int
    stages: dict[str, int] = field(default_factory=dict)  # stage_key -> stage id in ``version_id``
    fields: dict[str, int] = field(default_factory=dict)  # field key -> field_definition id (if any)


def make_work_type(session, name: str = "ניהול ניסויים", field_keys: tuple[str, ...] = ()) -> tuple[int, dict[str, int]]:
    """A work type with simple text fields (through ``store`` like any other service). Returns (id, {key: id})."""
    work_type_id = store.insert(
        session,
        "work_type",
        store.add_norm({"name": name, "applies_task": 1}),
        kind="work_type",
    )
    ids = {}
    for position, key in enumerate(field_keys, start=1):
        ids[key] = store.insert(
            session,
            "field_definition",
            {"work_type_id": work_type_id, "key": key, "label": f"שדה {key}", "data_type": "text", "position": position},
            kind="field_definition",
        )
    return work_type_id, ids


def make_linear(
    session, name: str, stage_names: tuple[str, ...] = ("התחלה", "ביצוע", "סיום"), *, publish: bool = False
) -> Built:
    """A straight advance chain; the last stage is terminal. Keys are generated (``stage_1``...)."""
    definition_id = wd.create_definition(session, name)
    version_id = wd.ensure_draft(session, definition_id)
    built = Built(definition_id, version_id)
    previous = None
    for index, stage_name in enumerate(stage_names):
        stage_id = wd.add_stage(session, version_id, stage_name, is_terminal=index == len(stage_names) - 1)
        key = session.conn.execute("SELECT stage_key FROM stage_def WHERE id = ?", (stage_id,)).fetchone()[0]
        built.stages[key] = stage_id
        if previous is not None:
            wd.add_transition(session, previous, stage_id, "advance")
        previous = stage_id
    if publish:
        wd.publish_draft(session, definition_id)
    return built


def build_experiments(
    session, name: str = "ניהול ניסויים", *, publish: bool = False, with_fields: bool = True
) -> Built:
    """The 8-stage experiment shape: optional stages, skips, a rework loop 7 -> 5/6, branches, gates with
    override flags, deliverables and step templates. Keys: goal, design, prepare, calibrate, execute, analyze,
    verify, summarize."""
    definition_id = wd.create_definition(session, name, "תהליך לדוגמה לניסוי מדעי")
    version_id = wd.ensure_draft(session, definition_id)
    s = session
    spec = [
        ("goal", "הגדרת מטרת הניסוי", {"duration_days": 3}),
        ("design", "תכנון הניסוי", {"duration_days": 5, "owner_label": "חוקר ראשי"}),
        ("prepare", "הכנות ואישורים", {"is_optional": True, "duration_days": 7, "duration_basis": "workdays"}),
        ("calibrate", "כיול ובדיקת מוכנות", {"is_optional": True, "duration_days": 2}),
        ("execute", "ביצוע הניסוי", {"duration_days": 10, "require_steps_done": True}),
        ("analyze", "עיבוד וניתוח נתונים", {"duration_days": 6}),
        ("verify", "אימות ובקרת תוצאות", {"reviewer_label": "בודק", "exit_criteria": "התוצאות הושוו לקריטריוני ההצלחה"}),
        ("summarize", "סיכום ותיעוד", {"is_terminal": True, "duration_days": 4}),
    ]
    ids = {key: wd.add_stage(s, version_id, title, stage_key=key, **extra) for key, title, extra in spec}
    built = Built(definition_id, version_id, ids)
    keys = [k for k, _, _ in spec]
    for left, right in zip(keys, keys[1:], strict=False):
        wd.add_transition(s, ids[left], ids[right], "advance")
    wd.add_transition(s, ids["design"], ids["execute"], "skip", label="ניסוי פשוט: בלי הכנות וכיול")
    wd.add_transition(s, ids["design"], ids["calibrate"], "skip")
    wd.add_transition(s, ids["prepare"], ids["execute"], "skip")
    wd.add_transition(s, ids["verify"], ids["execute"], "rework", label="הרצה חוזרת", requires_reason=True)
    wd.add_transition(s, ids["verify"], ids["analyze"], "rework", label="ניתוח מחדש", requires_reason=True)
    wd.add_transition(s, ids["execute"], ids["summarize"], "branch", label="הפסקת הניסוי", requires_reason=True)
    wd.add_transition(s, ids["verify"], ids["summarize"], "branch", label="תוצאה לא חד-משמעית", requires_reason=True)
    wd.add_transition(s, ids["summarize"], ids["verify"], "reopen", requires_reason=True)
    wd.add_gate(s, ids["prepare"], "אישור התחלת ניסוי", kind="approval", approver_label="ראש המעבדה", allow_override=True)
    wd.add_gate(s, ids["calibrate"], "מוכנות הציוד", kind="checklist", applies_on="exit")
    wd.add_gate(s, ids["execute"], "כל הנתונים הגולמיים נשמרו", kind="deliverable", allow_override=False)
    wd.add_gate(s, ids["verify"], "אישור תוצאות", kind="approval", approver_label="בודק", allow_override=False)
    wd.add_gate(s, ids["summarize"], "מוכנות לסגירה", kind="checklist", applies_on="entry", allow_override=True)
    wd.add_deliverable(s, ids["design"], "תכנית הניסוי", required=True)
    wd.add_deliverable(s, ids["execute"], "נתונים גולמיים", required=True)
    wd.add_deliverable(s, ids["execute"], "יומן הרצה", required=False)
    wd.add_deliverable(s, ids["summarize"], "דוח סיכום", required=True)
    for key, steps in {
        "goal": ("ניסוח שאלת המחקר", "הגדרת קריטריוני הצלחה"),
        "design": ("הגדרת משתנים ובקרות", "קביעת מספר חזרות"),
        "execute": ("ביצוע המדידות", "תיעוד סטיות"),
    }.items():
        for title in steps:
            wd.add_step_template(s, ids[key], title)
    wd.add_step_template(s, ids["analyze"], "ניתוח סטטיסטי", weight=2.0)
    wd.add_step_template(s, ids["analyze"], "הפקת גרפים", weight=1.0)
    if with_fields:
        _, fields = make_work_type(session, f"סוג של {name}", ("objective", "hypothesis", "protocol_version"))
        built.fields = fields
        wd.add_required_field(s, ids["goal"], fields["objective"])
        wd.add_required_field(s, ids["goal"], fields["hypothesis"])
        wd.add_required_field(s, ids["execute"], fields["protocol_version"])
    if publish:
        wd.publish_draft(session, definition_id)
    return built


def build_lifecycle(session, name: str = "מחזור חיי פרויקט", *, publish: bool = False) -> Built:
    """The 7-stage lifecycle shape: procurement/legal stages are optional and can be skipped; stage 6 can be
    reworked from launch; approvals with and without override. Keys: discovery, market, tender, trials,
    contract, delivery, launch."""
    definition_id = wd.create_definition(session, name)
    version_id = wd.ensure_draft(session, definition_id)
    s = session
    spec = [
        ("discovery", "גילוי ותיאום פנימי", {}),
        ("market", "חקר שוק וסינון ספקים", {"is_optional": True}),
        ("tender", "מכרז ובחירת ספק", {"is_optional": True}),
        ("trials", "ניסויים ואימות", {}),
        ("contract", "התקשרות והסדרה משפטית", {"is_optional": True}),
        ("delivery", "ביצוע, מעקב ובקרה", {}),
        ("launch", "השקה, העברה וסגירה", {"is_terminal": True}),
    ]
    ids = {key: wd.add_stage(s, version_id, title, stage_key=key, **extra) for key, title, extra in spec}
    built = Built(definition_id, version_id, ids)
    keys = [k for k, _, _ in spec]
    for left, right in zip(keys, keys[1:], strict=False):
        wd.add_transition(s, ids[left], ids[right], "advance")
    wd.add_transition(s, ids["discovery"], ids["tender"], "skip", label="עבודה פנימית: בלי סינון ספקים")
    wd.add_transition(s, ids["discovery"], ids["trials"], "skip", label="עבודה פנימית: בלי רכש")
    wd.add_transition(s, ids["market"], ids["trials"], "skip")
    wd.add_transition(s, ids["trials"], ids["delivery"], "skip", label="בלי התקשרות משפטית")
    wd.add_transition(s, ids["trials"], ids["tender"], "rework", label="חזרה לבחירת ספק", requires_reason=True)
    wd.add_transition(s, ids["launch"], ids["delivery"], "rework", label="חזרה לביצוע", requires_reason=True)
    wd.add_transition(s, ids["launch"], ids["launch"], "rework", label="השלמת תיעוד")
    wd.add_transition(s, ids["launch"], ids["delivery"], "reopen", requires_reason=True)
    wd.add_gate(s, ids["discovery"], "אישור פנימי של מטרות והיקף", kind="approval", approver_label="נותן החסות")
    wd.add_gate(s, ids["tender"], "החלטת בחירת ספק", kind="approval", approver_label="ועדת בחירה", allow_override=False)
    wd.add_gate(s, ids["trials"], "החלטת המשך", kind="approval", approver_label="מוביל הפרויקט", allow_override=True)
    wd.add_gate(s, ids["contract"], "מסמכי התקשרות", kind="deliverable")
    wd.add_gate(s, ids["launch"], "אישור סגירה", kind="approval", allow_override=False)
    wd.add_deliverable(s, ids["discovery"], "אמנת פרויקט", required=True)
    wd.add_deliverable(s, ids["discovery"], "מסמך דרישות", required=True)
    wd.add_deliverable(s, ids["contract"], "הסכם מסגרת", required=True)
    wd.add_deliverable(s, ids["launch"], "מסמכי העברה", required=True)
    wd.add_step_template(s, ids["delivery"], "פגישת פתיחה")
    wd.add_step_template(s, ids["delivery"], "דוח סטטוס", weight=1.0)
    wd.add_step_template(s, ids["launch"], "תחקיר לקחים")
    if publish:
        wd.publish_draft(session, definition_id)
    return built


def new_version(session, definition_id: int) -> int:
    """Open a draft on a published definition and return its id (clone of the published version)."""
    return wd.ensure_draft(session, definition_id)


def stage_by_key(conn, version_id: int, stage_key: str) -> int:
    """Stage id for (version, key)."""
    row = conn.execute("SELECT id FROM stage_def WHERE version_id = ? AND stage_key = ?", (version_id, stage_key)).fetchone()
    assert row is not None, (version_id, stage_key)
    return int(row[0])


def audit_ops(conn, entity_kind: str | None = None) -> list[str]:
    """Operations written to the audit log, oldest first (optionally for one entity kind)."""
    if entity_kind is None:
        rows = conn.execute("SELECT operation FROM audit_log ORDER BY id").fetchall()
    else:
        rows = conn.execute("SELECT operation FROM audit_log WHERE entity_kind = ? ORDER BY id", (entity_kind,)).fetchall()
    return [r[0] for r in rows]


def row_counts(conn) -> dict[str, int]:
    """Row counts of every table the builder writes (to prove atomic rollback)."""
    tables = (
        "workflow_definition", "workflow_version", "stage_def", "stage_required_field", "transition_def",
        "gate_def", "deliverable_def", "step_template", "audit_log",
    )
    sql = {t: "SELECT COUNT(*) FROM " + t for t in tables}  # static table names, no user input
    return {t: conn.execute(q).fetchone()[0] for t, q in sql.items()}
