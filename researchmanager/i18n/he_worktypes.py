"""Hebrew catalog part: Work types and processes page, field/stage/transition/gate editors, flowchart, previews.

Keys are namespaced (see he.py rules). A duplicate key anywhere is an import-time error.

This part currently holds the strings of ``core/worktypes.py``: field type names, entity names, the duplicate-name
pattern, audit operation labels and the error messages of the work type / custom field service."""

PART: dict[str, str] = {
    # ------------------------------------------------------------------ field data types (display names)
    "worktype.fieldtype.text": "טקסט קצר",
    "worktype.fieldtype.longtext": "טקסט ארוך",
    "worktype.fieldtype.number": "מספר",
    "worktype.fieldtype.date": "תאריך",
    "worktype.fieldtype.bool": "כן/לא",
    "worktype.fieldtype.choice": "בחירה",
    "worktype.fieldtype.multichoice": "בחירה מרובה",
    "worktype.fieldtype.person": "אדם",
    "worktype.fieldtype.resource": "משאב",
    # ------------------------------------------------------------------ entities a type can apply to
    "worktype.entity.task": "משימות",
    "worktype.entity.project": "פרויקטים",
    "worktype.entity.subproject": "תת-פרויקטים",
    # ------------------------------------------------------------------ duplicate naming
    "worktype.copy_name": "העתק של {name}",
    "worktype.copy_name_n": "העתק של {name} ({n})",
    # ------------------------------------------------------------------ audit operations
    "audit.op.work_type_created": "נוצר סוג",
    "audit.op.work_type_updated": "פרטי הסוג עודכנו",
    "audit.op.work_type_duplicated": "הסוג שוכפל",
    "audit.op.work_type_archived": "הסוג הועבר לארכיון",
    "audit.op.work_type_restored": "הסוג שוחזר מהארכיון",
    "audit.op.work_type_workflow_set": "תהליך ברירת המחדל של הסוג עודכן",
    "audit.op.field_created": "נוצר שדה מותאם",
    "audit.op.field_updated": "השדה המותאם עודכן",
    "audit.op.field_archived": "השדה המותאם הועבר לארכיון",
    "audit.op.field_restored": "השדה המותאם שוחזר מהארכיון",
    "audit.op.fields_reordered": "סדר השדות המותאמים שונה",
    "audit.op.choice_added": "נוספה אפשרות בחירה",
    "audit.op.choice_renamed": "שם אפשרות הבחירה שונה",
    "audit.op.choice_recolored": "צבע אפשרות הבחירה שונה",
    "audit.op.choice_archived": "אפשרות הבחירה הועברה לארכיון",
    "audit.op.choice_restored": "אפשרות הבחירה שוחזרה מהארכיון",
    "audit.op.choices_reordered": "סדר אפשרויות הבחירה שונה",
    "audit.op.field_values_set": "ערכי שדות מותאמים עודכנו",
    # ------------------------------------------------------------------ errors: work types and fields
    "error.worktype_applies_none": "יש לבחור לפחות ישות אחת שהסוג חל עליה: משימה, פרויקט או תת-פרויקט.",
    "error.worktype_applies_in_use": "לא ניתן להסיר את החלות של הסוג על {entity}, משום שקיימים פריטים כאלה "
    "המשויכים לסוג.",
    "error.worktype_archived_edit": "הפריט נמצא בארכיון. יש לשחזר אותו לפני שמבצעים בו שינויים.",
    "error.worktype_reorder_mismatch": "רשימת הסדר החדש אינה תואמת לפריטים הקיימים. "
    "יש לכלול כל פריט פעיל פעם אחת בדיוק.",
    "error.worktype_key_invalid": "המפתח אינו תקין. נדרשים לפחות שני תווים: אותיות לטיניות קטנות, ספרות "
    "וקו תחתון (מפתח של שדה חייב להתחיל באות).",
    "error.worktype_key_duplicate": "כבר קיים פריט עם אותו מפתח.",
    "error.worktype_field_immutable": "לא ניתן לשנות את סוג הנתונים או את המפתח של שדה קיים. "
    "ניתן להעביר אותו לארכיון וליצור שדה חדש.",
    "error.worktype_field_rules_invalid": "כללי האימות של השדה אינם תקינים. מותר להגדיר רק ערך מינימום, "
    "ערך מרבי ואורך מרבי, בהתאם לסוג השדה.",
    "error.worktype_icon_unknown": "הסמל שנבחר אינו קיים בערכת הסמלים של התוכנה.",
    "error.worktype_field_not_choice": "אפשרויות בחירה מוגדרות רק בשדה מסוג בחירה או בחירה מרובה.",
    # ------------------------------------------------------------------ errors: field values
    "error.fieldvalue_unknown_field": "השדה {name_ltr} אינו קיים.",
    "error.fieldvalue_not_applicable": "השדה \"{field}\" אינו שייך לסוג של הפריט.",
    "error.fieldvalue_type": "הערך בשדה \"{field}\" אינו מתאים לסוג השדה.",
    "error.fieldvalue_too_small": "הערך בשדה \"{field}\" קטן מהמינימום המותר ({limit}).",
    "error.fieldvalue_too_large": "הערך בשדה \"{field}\" גדול מהמקסימום המותר ({limit}).",
    "error.fieldvalue_too_long": "הטקסט בשדה \"{field}\" ארוך מדי (עד {limit} תווים).",
    "error.fieldvalue_duplicate": "לשדה \"{field}\" הוגדרו כמה ערכים בבת אחת.",
    "error.fieldvalue_choice_unknown": "האפשרות שנבחרה אינה קיימת בשדה \"{field}\".",
    "error.fieldvalue_required_missing": "יש למלא את השדות הבאים: {fields}",
}
