"""Hebrew catalog part: deadline statuses, independent flags, threshold sources and policy errors.

Keys are namespaced (see he.py rules). A duplicate key anywhere is an import-time error.

Tone: constructive and neutral (spec section 16: follow-ups are never punishment), so an overdue item reads
"מועד יעד שחלף" and not "failed". Terminology follows the people catalog (people.event.deadline_*): the notion
is always "מועד יעד" (due date), never a second phrase for the same thing.
"""

PART: dict[str, str] = {
    # ------------------------------------------------------------------ status (exactly one per item)
    "deadline.status.inactive": "לא פעיל",
    "deadline.status.completed_on_time": "הושלם במועד",
    "deadline.status.completed_late": "הושלם באיחור",
    "deadline.status.unscheduled": "ללא מועד יעד",
    "deadline.status.normal": "תקין",
    "deadline.status.approaching": "מועד יעד מתקרב",
    "deadline.status.today": "מועד היעד היום",
    "deadline.status.overdue": "מועד יעד שחלף",
    "deadline.status.extended_delay": "פיגור ממושך",
    "deadline.status.inactive.help": "הפריט בארכיון או בוטל, ולכן אין מעקב אחר מועד היעד שלו.",
    "deadline.status.completed_on_time.help": "הפריט הושלם ולא אחרי מועד היעד המאושר הנוכחי. כשלא נרשם תאריך סיום "
    "בפועל או שלא נקבע מועד יעד, אי אפשר לקבוע איחור, ולכן הפריט נחשב כהושלם במועד.",
    "deadline.status.completed_late.help": "הפריט הושלם אחרי מועד היעד המאושר הנוכחי.",
    "deadline.status.unscheduled.help": "לא נקבע מועד יעד נוכחי.",
    "deadline.status.normal.help": "מועד היעד רחוק מעבר לסף ההתראה המוקדמת.",
    "deadline.status.approaching.help": "מועד היעד בתוך טווח ההתראה המוקדמת.",
    "deadline.status.today.help": "מועד היעד הוא היום.",
    "deadline.status.overdue.help": "מועד היעד חלף לאחרונה. מומלץ לבדוק מה נדרש כדי להתקדם.",
    "deadline.status.extended_delay.help": "מועד היעד חלף לפני זמן רב מעבר לסף הפיגור. מומלץ לעדכן מועד או לטפל בחסם.",
    # ------------------------------------------------------------------ independent flags (not statuses)
    "deadline.flag.at_risk": "בסיכון",
    "deadline.flag.delayed": "מועד יעד נדחה",
    "deadline.flag.schedule_changed": "לוח זמנים שונה",
    "deadline.flag.blocked": "חסום",
    "deadline.flag.alerts_suppressed": "התראות מושתקות",
    "deadline.flag.at_risk.help": "התחזית לסיום מאוחרת ממועד היעד המאושר הנוכחי.",
    "deadline.flag.delayed.help": "מועד היעד המאושר נדחה לתאריך מאוחר מקו הבסיס המקורי. זה מצב נפרד מחלוף המועד "
    "(היום אחרי המועד הנוכחי) ומסיכון (התחזית חורגת מהמועד הנוכחי).",
    "deadline.flag.schedule_changed.help": "מועד היעד המאושר הנוכחי שונה מקו הבסיס שנקבע במקור.",
    "deadline.flag.blocked.help": "מצב הביצוע הוא חסום. זה מצב נפרד ממצב מועד היעד.",
    "deadline.flag.alerts_suppressed.help": "התראות רגילות על מועדים אינן מופקות עבור פריט זה, וההיסטוריה שלו נשמרת.",
    # ------------------------------------------------------------------ why alerts are suppressed
    "deadline.suppress.archived": "הפריט בארכיון",
    "deadline.suppress.cancelled": "הפריט בוטל",
    "deadline.suppress.completed": "הפריט הושלם",
    "deadline.suppress.policy": "ההתראות הושתקו בהגדרת הספים",
    # ------------------------------------------------------------------ where a threshold comes from
    "deadline.source.task": "הגדרה של המשימה",
    "deadline.source.work_type": "הגדרה של הסוג",
    "deadline.source.project": "הגדרה של פרויקט",
    "deadline.source.workspace": "הגדרת סביבת העבודה",
    "deadline.source.builtin": "ברירת המחדל של המערכת",
    # ------------------------------------------------------------------ computed numbers and policy fields
    "deadline.remaining_days": "ימים עד המועד",
    "deadline.approved_deviation": "סטייה מאושרת מקו הבסיס (ימים)",
    "deadline.forecast_deviation": "סטיית התחזית מהמועד (ימים)",
    "deadline.actual_lateness": "איחור בפועל (ימים)",
    "deadline.actual_date_missing": "לא נרשם תאריך סיום בפועל",
    "deadline.policy.approaching_days": "התראה מוקדמת (ימים לפני המועד)",
    "deadline.policy.extended_days": "פיגור ממושך (ימים אחרי המועד)",
    "deadline.policy.suppress_alerts": "השתקת התראות מועד",
    "deadline.policy.source_line": "מקור הספים: {source}",
    # ------------------------------------------------------------------ audit operations
    "audit.op.deadline_policy_created": "הוגדרו ספי מועדים",
    "audit.op.deadline_policy_updated": "ספי המועדים עודכנו",
    "audit.op.deadline_policy_cleared": "ספי המועדים הוסרו",
    # ------------------------------------------------------------------ errors (area specific; bad_date etc. are shared)
    "error.bad_approaching_days": "מספר הימים להתראה מוקדמת חייב להיות מספר שלם בין {minimum} לבין {maximum}.",
    "error.bad_extended_days": "מספר הימים לפיגור ממושך חייב להיות מספר שלם בין {minimum} לבין {maximum}.",
    "error.bad_policy_scope": "היקף הספים אינו מוכר. ההיקפים האפשריים: סביבת עבודה, פרויקט, סוג או משימה.",
    "error.bad_policy_target": "יעד הספים אינו תואם להיקף שנבחר: ספי סביבת העבודה אינם מכוונים לפריט מסוים, "
    "וכל היקף אחר מחייב פריט מסוים.",
}
