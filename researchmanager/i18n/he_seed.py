"""Hebrew catalog part: seed defaults and built-in templates.

Only the messages ``core/seed.py`` itself introduces live here. The Hebrew names the seed puts into a new
workspace (categories, priorities, status labels, the two work types and their workflow templates) are DATA of
``core/seed_data.py`` and ``resources/templates/*.yaml``; the user may rename every one of them.

* ``seed.actor``           actor label of the audit row written when the defaults are first added
* ``seed.version_note``    note of version 1 of every built-in workflow
* ``seed.kind.*``          what a restored/skipped item is (``RestoreReport.lines``)
* ``seed.skip.*``          why an item was not added again
* ``seed.status_fallback*`` the name of a built-in status label whose shipped name another state's label holds
* ``seed.restore.*``       lines of the restore report
* ``audit.op.*``           the audit operations: defaults added, defaults restored, a row marked as built-in
* ``error.seed_template``  a bundled template file is missing or damaged (a broken installation)
"""

PART: dict[str, str] = {
    "seed.actor": "מערכת",
    "seed.version_note": "תבנית מובנית, גרסה ראשונה",
    "seed.kind.category": "קטגוריה",
    "seed.kind.priority": "עדיפות",
    "seed.kind.status": "תווית מצב",
    "seed.kind.work_type": "סוג",
    "seed.kind.workflow": "תהליך",
    "seed.skip.name_taken": "השם כבר בשימוש",
    "seed.skip.dependency_missing": "פריט שהוא תלוי בו חסר או אינו זמין",
    "seed.status_fallback": "{name} (מצב ביצוע)",
    "seed.status_fallback_n": "{name} (מצב ביצוע {n})",
    "seed.restore.added": "נוסף: {kind} {name}",
    "seed.restore.skipped": "לא נוסף ({reason}): {kind} {name}",
    "seed.restore.nothing": "כל פריטי ברירת המחדל קיימים, ולכן לא נוסף דבר. מה ששונה או הועבר לארכיון לא שוחזר.",
    "audit.op.defaults_seeded": "נוספו הגדרות ברירת המחדל",
    "audit.op.defaults_restored": "שוחזרו פריטי ברירת מחדל שחסרו",
    "audit.op.builtin_marked": "סומן כפריט ברירת מחדל מובנה",
    "error.seed_template": (
        "קובץ התבנית המובנה {name_ltr} חסר או פגום, ולכן לא ניתן ליצור את הגדרות ברירת המחדל. "
        "יש להתקין מחדש את התוכנה."
    ),
}
