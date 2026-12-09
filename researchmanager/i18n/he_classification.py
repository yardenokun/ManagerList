"""Hebrew catalog part: Categories, subjects, tags, priorities, status labels page; classification service
errors and audit labels.

Keys are namespaced (see he.py rules). A duplicate key anywhere is an import-time error."""

PART: dict[str, str] = {
    # ------------------------------------------------------------------ service errors (core/classification.py)
    "error.invalid_color": "הצבע שנבחר אינו תקין.",
    "error.subject_too_deep": "לא ניתן ליצור היררכיית נושאים עמוקה יותר מ-{limit} רמות.",
    "error.state_needs_label": "לא ניתן להעביר לארכיון את התווית הפעילה היחידה של המצב \"{state_label}\". "
    "לכל מצב ביצוע חייבת להישאר תווית פעילה אחת לפחות.",
    "error.semantic_locked": "לא ניתן לשנות את מצב הביצוע של תווית קיימת. יש ליצור תווית חדשה "
    "ולהעביר את הישנה לארכיון.",
    "error.archived_item": "הפריט נמצא בארכיון ולכן אינו חלק מסדר הרשימה. יש לשחזר אותו קודם.",
    # ------------------------------------------------------------------ execution states (status label mapping)
    "classification.state.not_started": "טרם התחיל",
    "classification.state.in_progress": "בביצוע",
    "classification.state.waiting": "בהמתנה",
    "classification.state.blocked": "חסום",
    "classification.state.on_hold": "מוקפא",
    "classification.state.completed": "הושלם",
    "classification.state.cancelled": "בוטל",
    # ------------------------------------------------------------------ audit operations
    "audit.op.category_created": "קטגוריה נוצרה",
    "audit.op.category_updated": "קטגוריה עודכנה",
    "audit.op.category_moved": "סדר הקטגוריות שונה",
    "audit.op.category_archived": "קטגוריה הועברה לארכיון",
    "audit.op.category_restored": "קטגוריה שוחזרה",
    "audit.op.subject_created": "נושא נוצר",
    "audit.op.subject_updated": "נושא עודכן",
    "audit.op.subject_moved": "סדר הנושאים שונה",
    "audit.op.subject_reparented": "נושא הועבר תחת נושא אחר",
    "audit.op.subject_archived": "נושא הועבר לארכיון",
    "audit.op.subject_restored": "נושא שוחזר",
    "audit.op.tag_created": "תגית נוצרה",
    "audit.op.tag_updated": "תגית עודכנה",
    "audit.op.tag_archived": "תגית הועברה לארכיון",
    "audit.op.tag_restored": "תגית שוחזרה",
    "audit.op.priority_created": "עדיפות נוצרה",
    "audit.op.priority_updated": "עדיפות עודכנה",
    "audit.op.priority_moved": "סדר העדיפויות שונה",
    "audit.op.priority_archived": "עדיפות הועברה לארכיון",
    "audit.op.priority_restored": "עדיפות שוחזרה",
    "audit.op.status_label_created": "תווית מצב נוצרה",
    "audit.op.status_label_updated": "תווית מצב עודכנה",
    "audit.op.status_label_moved": "סדר תוויות המצב שונה",
    "audit.op.status_label_default_changed": "ברירת המחדל של מצב הביצוע שונתה",
    "audit.op.status_label_archived": "תווית מצב הועברה לארכיון",
    "audit.op.status_label_restored": "תווית מצב שוחזרה",
}
