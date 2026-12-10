"""Hebrew catalog part: Projects page and project editor/tabs.

Service side (``core/projects.py``): messages of the project-only error codes and the audit labels of the project
operations. The codes shared with tasks (``item_archived``, ``container_archived``, ``invalid_state``...) and the
History texts are in ``he_tasks``.

Keys are namespaced (see he.py rules). A duplicate key anywhere is an import-time error."""

PART: dict[str, str] = {
    # ------------------------------------------------------------------ service errors
    "error.has_active_items": "בפרויקט יש פריטים פעילים (תתי-פרויקטים: {subprojects}, משימות: {tasks}). "
    "אפשר להעביר לארכיון גם אותם יחד עם הפרויקט, או לטפל בהם תחילה.",
    "error.depth_limit": "לא ניתן ליצור היררכיית פרויקטים עמוקה יותר מ-{limit} רמות.",
    "error.self_relation": "פרויקט אינו יכול להיות קשור לעצמו.",
    # ------------------------------------------------------------------ names the services generate
    "projects.copy_name": "{name} - עותק",
    "projects.copy_name_n": "{name} - עותק {n}",
    # ------------------------------------------------------------------ audit operations
    "audit.op.project_created": "פרויקט נוצר",
    "audit.op.project_duplicated": "פרויקט שוכפל",
    "audit.op.project_updated": "פרטי הפרויקט עודכנו",
    "audit.op.project_state_changed": "מצב הביצוע של הפרויקט שונה",
    "audit.op.project_moved": "הפרויקט הועבר תחת פרויקט אחר",
    "audit.op.project_archived": "הפרויקט הועבר לארכיון",
    "audit.op.project_restored": "הפרויקט שוחזר מהארכיון",
    "audit.op.project_deleted": "הפרויקט נמחק",
    "audit.op.project_leader_changed": "מוביל הפרויקט שונה",
    "audit.op.project_members_changed": "משתתפי הפרויקט שונו",
    "audit.op.project_tags_changed": "תגיות הפרויקט שונו",
    "audit.op.project_relation_added": "נוסף קשר לפרויקט אחר",
    "audit.op.project_relation_removed": "הקשר לפרויקט אחר הוסר",
}
