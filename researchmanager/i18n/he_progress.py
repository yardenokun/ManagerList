"""Hebrew catalog part: progress labels, issue messages and denominator texts (see core/progress.py).

Keys are namespaced (see he.py rules). A duplicate key anywhere is an import-time error.
Every ``progress.basis.<value>`` matches a ``Basis`` member and every ``progress.issue.<code>`` matches an entry of
``ISSUES``; tests/test_progress.py enforces both directions.
"""

PART: dict[str, str] = {
    # ------------------------------------------------------------------ what a figure is based on
    "progress.basis.binary": "לפי השלמה בלבד (הושלמה או טרם הושלמה)",
    "progress.basis.equal_steps": "לפי צעדים שהושלמו (משקל שווה לכל צעד)",
    "progress.basis.weighted_steps": "לפי צעדים משוקללים",
    "progress.basis.weighted_steps_partial": "לפי צעדים משוקללים, כולל השלמה חלקית",
    "progress.basis.manual": "הוזן ידנית",
    "progress.basis.completed": "המשימה הושלמה (לפי מצב הביצוע)",
    "progress.basis.cancelled": "המשימה בוטלה ואינה נכללת בהתקדמות העבודה",
    "progress.basis.tasks_equal": "מצטבר ממשימות (משקל שווה לכל משימה)",
    "progress.basis.tasks_effort": "מצטבר ממשימות, משוקלל לפי מאמץ מוערך",
    "progress.basis.tasks_custom": "מצטבר ממשימות, משוקלל לפי משקל מותאם",
    "progress.basis.subprojects_equal": "ממוצע שווה של תתי-הפרויקטים",
    "progress.basis.stages": "לפי שלבי התהליך שהושלמו",
    "progress.basis.milestones": "לפי אבני דרך שהושגו",
    # ------------------------------------------------------------------ denominators
    "progress.denominator": "{done} מתוך {total}",
    "progress.based_on": "משימות שנלקחו בחשבון: {used} מתוך {total}",
    "progress.completed_ratio": "משימות שהושלמו: {done} מתוך {total}",
    "progress.units_used": "חלקי הפרויקט שנכללו בממוצע: {used} מתוך {total}",
    "progress.excluded_cancelled": "משימות שבוטלו (לא נכללו): {n}",
    "progress.excluded_archived": "משימות בארכיון שלא הושלמו (לא נכללו): {n}",
    "progress.excluded_container": "משימות בתת-פרויקט שבוטל או שהועבר לארכיון ולא הושלם (לא נכללו): {n}",
    "progress.excluded_no_weight": "משימות ללא המשקל הנדרש (לא נכללו): {n}",
    "progress.excluded_no_progress": "משימות ללא ערך התקדמות (לא נכללו): {n}",
    "progress.remaining_effort": "מאמץ שנותר (הערכה, בשעות): {hours}",
    "progress.remaining_effort_basis": "הערכת המאמץ שנותר מבוססת על משימות עם הערכה: {used} מתוך {total}",
    "progress.without_estimate": "משימות ללא הערכת מאמץ: {n}",
    "progress.stages_completed": "שלבים שהושלמו: {done} מתוך {total}",
    "progress.stages_skipped": "שלבים אופציונליים שדולגו (לא נספרו): {n}",
    "progress.stages_superseded": "שלבים שהוחלפו (לא נספרו): {n}",
    "progress.milestones_reached": "אבני דרך שהושגו: {done} מתוך {total}",
    "progress.milestones_cancelled": "אבני דרך שבוטלו (לא נכללו): {n}",
    # ------------------------------------------------------------------ issues: status contradicts progress
    "progress.issue.completed_open_steps": "המשימה מסומנת כהושלמה אך נותרו בה צעדים שלא הושלמו.",
    "progress.issue.completed_manual_below_full": "המשימה מסומנת כהושלמה אך ההתקדמות שהוזנה ידנית נמוכה מ-100%.",
    "progress.issue.not_started_with_progress": "המשימה מסומנת כטרם התחילה אך כבר קיימת בה התקדמות.",
    "progress.issue.open_at_full_progress": "כל העבודה במשימה הושלמה אך היא עדיין לא סומנה כהושלמה.",
    "progress.issue.required_stage_skipped": "שלב שאינו אופציונלי דולג ולכן אינו נספר כשלב שהושלם.",
    "progress.issue.project_completed_open_tasks": "הפרויקט מסומן כהושלם אך נותרו בו משימות שלא הושלמו.",
    "progress.issue.project_not_started_with_progress": "הפרויקט מסומן כטרם התחיל אך כבר קיימת בו התקדמות.",
    "progress.issue.project_open_at_full_progress": "כל העבודה בפרויקט הושלמה אך הוא עדיין לא סומן כהושלם.",
    # ------------------------------------------------------------------ issues: invalid data
    "progress.issue.manual_out_of_range": "ערך ההתקדמות שהוזן ידנית אינו תקין (נדרש מספר בין 0 ל-100).",
    "progress.issue.step_weight_invalid": "בחלק מהצעדים המשקל אינו תקין (נדרש מספר חיובי). חושב משקל 1 לכל צעד כזה.",
    "progress.issue.step_fraction_invalid": "בחלק מהצעדים אחוז ההשלמה אינו תקין או אינו תואם למצב הצעד.",
    # ------------------------------------------------------------------ issues: missing data
    "progress.issue.manual_missing": "לא הוזן ערך התקדמות ידני ולכן ההתקדמות אינה זמינה.",
    "progress.issue.no_eligible_tasks": "אין משימות שניתן לחשב מהן התקדמות.",
    "progress.issue.no_progress_values": "לאף אחת מהמשימות הרלוונטיות אין ערך התקדמות.",
    "progress.issue.no_weighted_tasks": "לאף משימה אין את המשקל הנדרש לשיטת השקלול שנבחרה ולכן ההתקדמות אינה זמינה.",
    "progress.issue.tasks_without_weight": "חלק מהמשימות חסרות את המשקל הנדרש לשיטת השקלול ולכן לא נכללו בחישוב.",
    "progress.issue.tasks_without_progress": "בחלק מהמשימות אין ערך התקדמות ולכן הן לא נכללו בחישוב.",
    "progress.issue.no_stages_counted": "אין שלבים שנספרים בהתקדמות לפי שלבים ולכן ההתקדמות אינה זמינה.",
    "progress.issue.no_milestones_counted": "אין אבני דרך שנספרות ולכן ההתקדמות לפי אבני דרך אינה זמינה.",
    # ------------------------------------------------------------------ issues: documented fallbacks
    "progress.issue.no_applicable_steps": "אין צעדים רלוונטיים ולכן ההתקדמות חושבה לפי השלמת המשימה בלבד.",
    "progress.issue.step_weight_missing": "בחלק מהצעדים לא הוגדר משקל. חושב משקל 1 לכל צעד כזה.",
    "progress.issue.step_fraction_ignored": "הוזנה השלמה חלקית בצעדים אך שיטת החישוב סופרת רק צעדים שהושלמו במלואם.",
}
