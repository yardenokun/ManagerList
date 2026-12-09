"""Hebrew catalog part: People page, person editor, people service errors and audit labels.

Keys are namespaced (see he.py rules). A duplicate key anywhere is an import-time error."""

PART: dict[str, str] = {
    # ------------------------------------------------------------------ service errors (core/people.py)
    "error.invalid_email": "כתובת הדוא״ל אינה תקינה. יש להזין כתובת מהצורה שם@דומיין.",
    "error.invalid_notify": "העדפות ההתראות אינן תקינות.",
    # ------------------------------------------------------------------ audit operations (core/people.py)
    "audit.op.person_created": "אדם נוסף",
    "audit.op.person_updated": "פרטי אדם עודכנו",
    "audit.op.person_notifications_updated": "העדפות ההתראות של אדם עודכנו",
    "audit.op.person_archived": "אדם הועבר לארכיון (לא פעיל)",
    "audit.op.person_restored": "אדם שוחזר (פעיל)",
    "audit.op.person_deleted": "אדם נמחק",
    # what a history view shows for a withheld value (core/people.py AUDIT_WITHHELD): only that it changed is recorded
    "people.audit_withheld": "הערך אינו נשמר ביומן",
    # ------------------------------------------------------------------ notification preferences
    "people.channel.in_app": "התראות בתוך המערכת",
    "people.channel.windows": "התראות Windows",
    "people.channel.email": "טיוטת דוא״ל להצגה",
    "people.event.assignment": "שיוך למשימה או לפרויקט",
    "people.event.deadline_approaching": "מועד יעד מתקרב",
    "people.event.deadline_missed": "מועד יעד שחלף",
    "people.event.dependency_completed": "השלמת תלות",
    "people.event.milestone": "אבן דרך",
    "people.event.schedule_change": "שינוי בלוח הזמנים",
    "people.event.stage_review": "סקירת שלב או שער",
    "people.event.follow_up": "מעקב",
    "people.event.upcoming_review": "סקירה קרובה",
    "people.event.weekly_summary": "סיכום שבועי",
    "people.event.monthly_summary": "סיכום חודשי",
    # ------------------------------------------------------------------ roles (membership is not access)
    "people.role.leader": "מוביל",
    "people.role.participant": "משתתף",
    "people.role.reviewer": "בודק",
    "people.role.observer": "משקיף",
    "people.role.owner": "אחראי",
    "people.role.collaborator": "משתף פעולה",  # a task's collaborator, told apart from a project's participant
}
