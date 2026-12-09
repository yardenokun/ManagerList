"""Hebrew catalog part: Progress and deadline engine labels, service-level (validation) error messages.

Keys are namespaced (see he.py rules). A duplicate key anywhere is an import-time error."""

PART: dict[str, str] = {
    "error.required": "יש למלא את כל שדות החובה.",
    "error.too_long": "הטקסט ארוך מדי (עד {limit} תווים).",
    "error.bad_date": "התאריך אינו תקין. יש להזין תאריך בפורמט יום/חודש/שנה.",
    "error.entity_not_found": "הפריט לא נמצא. ייתכן שהוא נמחק או הועבר.",
    "error.duplicate_name": "כבר קיים פריט פעיל בשם זה.",
    "error.in_use": "לא ניתן למחוק פריט שנמצא בשימוש. אפשר להעביר אותו לארכיון.",
    "error.has_history": "לפריט יש היסטוריית עבודה ולכן לא ניתן למחוק אותו. אפשר להעביר אותו לארכיון.",
    "error.invalid_value": "הערך שהוזן אינו תקין.",
    "error.cycle": "הפעולה תיצור מעגל בהיררכיה או בתלויות ולכן אינה אפשרית.",
    "error.archived_ref": "הפריט שנבחר הועבר לארכיון ואינו זמין לשיוך חדש.",
}
