"""Hebrew catalog part: Classification page (categories, subjects, tags, priorities, status labels) and its editors.

Keys: ``clsui.<kind>.<text>`` for the five kinds (category, subject, tag, priority, status) and ``clsui.<text>`` for
what they share. Grammatical gender differs between the kinds (קטגוריה, תגית, עדיפות, תווית are feminine; נושא is
masculine), which is why the confirmation texts are per kind. No number agreement: counts are written "label: n".
"""

PART: dict[str, str] = {
    # ------------------------------------------------------------------ page
    "clsui.subtitle": "קטגוריות, נושאים, תגיות, עדיפויות ותוויות מצב. שינוי שם, צבע או סדר והעברה לארכיון "
    "אינם פוגעים ברשומות קיימות.",
    "clsui.tabs": "סוגי סיווג",
    "clsui.tab.category": "קטגוריות",
    "clsui.tab.subject": "נושאים",
    "clsui.tab.tag": "תגיות",
    "clsui.tab.priority": "עדיפויות",
    "clsui.tab.status": "תוויות מצב",
    # ------------------------------------------------------------------ shared
    "clsui.show_archived": "הצגת פריטים בארכיון",
    "clsui.move_up": "הזזה למעלה",
    "clsui.move_down": "הזזה למטה",
    "clsui.view": "הצגת פרטים",
    "clsui.archive_title": "העברה לארכיון",
    "clsui.col.color": "צבע",
    "clsui.col.usage": "שימוש",
    "clsui.col.rank": "דירוג",
    "clsui.col.default": "ברירת מחדל",
    "clsui.col.subject": "נושא",
    "clsui.col.label": "תווית",
    "clsui.row.active": "פעיל",
    "clsui.row.archived": "בארכיון",
    "clsui.usage.projects": "פרויקטים: {n}",
    "clsui.usage.tasks": "משימות: {n}",
    "clsui.usage.work_types": "סוגי משימות: {n}",
    "clsui.usage.none": "לא בשימוש",
    # ------------------------------------------------------------------ categories
    "clsui.category.intro": "קטגוריה מסווגת משימה או פרויקט באופן עצמאי: משימת רכש בתוך פרויקט מחקר נשארת "
    "בקטגוריית הרכש. אפשר להוסיף, לשנות שם וצבע, לסדר מחדש ולהעביר לארכיון.",
    "clsui.category.empty_title": "עדיין לא הוגדרו קטגוריות",
    "clsui.category.empty_hint": "קטגוריות מבדילות בין סוגי עבודה, למשל מחקר, פיתוח או רכש. "
    "הוסיפו את הקטגוריה הראשונה.",
    "clsui.category.add": "קטגוריה חדשה",
    "clsui.category.add_tip": "הוספת קטגוריה חדשה",
    "clsui.category.table": "טבלת קטגוריות",
    "clsui.category.archive_confirm": "להעביר את הקטגוריה \"{name}\" לארכיון?\n\n"
    "משימות ופרויקטים שכבר משויכים אליה ימשיכו להציג אותה, אך לא ניתן יהיה לשייך אותה לרשומות חדשות. "
    "אפשר לשחזר אותה בכל עת.\n\nשימוש כעת: {usage}",
    "clsui.category.new_title": "קטגוריה חדשה",
    "clsui.category.edit_title": "עריכת קטגוריה",
    "clsui.category.view_title": "פרטי קטגוריה",
    # ------------------------------------------------------------------ tags
    "clsui.tag.intro": "תגיות הן סימונים חופשיים. אפשר לתייג רשומה בכמה תגיות ולחפש לפיהן. "
    "הרשימה ממוינת לפי שם, וכותרות העמודות ניתנות למיון.",
    "clsui.tag.empty_title": "עדיין לא הוגדרו תגיות",
    "clsui.tag.empty_hint": "תגיות עוזרות לאתר רשומות לפי סימון חופשי, למשל דחוף ללקוח או ממתין לאישור. "
    "הוסיפו את התגית הראשונה.",
    "clsui.tag.add": "תגית חדשה",
    "clsui.tag.add_tip": "הוספת תגית חדשה",
    "clsui.tag.table": "טבלת תגיות",
    "clsui.tag.archive_confirm": "להעביר את התגית \"{name}\" לארכיון?\n\n"
    "רשומות שכבר מתויגות בה ימשיכו להציג אותה, אך לא ניתן יהיה לתייג בה רשומות חדשות. "
    "אפשר לשחזר אותה בכל עת.\n\nשימוש כעת: {usage}",
    "clsui.tag.new_title": "תגית חדשה",
    "clsui.tag.edit_title": "עריכת תגית",
    "clsui.tag.view_title": "פרטי תגית",
    # ------------------------------------------------------------------ priorities
    "clsui.priority.intro": "העדיפות הראשונה ברשימה היא הדחופה ביותר (דירוג 1). הסדר נקבע בעזרת חיצי ההזזה. "
    "שינוי הסדר אינו משנה את העדיפות שכבר נבחרה ברשומות.",
    "clsui.priority.empty_title": "עדיין לא הוגדרו עדיפויות",
    "clsui.priority.empty_hint": "עדיפויות קובעות את סדר הדחיפות, למשל גבוהה, בינונית ונמוכה. "
    "הוסיפו את העדיפות הראשונה.",
    "clsui.priority.add": "עדיפות חדשה",
    "clsui.priority.add_tip": "הוספת עדיפות חדשה",
    "clsui.priority.table": "טבלת עדיפויות",
    "clsui.priority.archive_confirm": "להעביר את העדיפות \"{name}\" לארכיון?\n\n"
    "רשומות שכבר מסומנות בה ימשיכו להציג אותה, אך לא ניתן יהיה לבחור בה ברשומות חדשות. "
    "הדירוג של שאר העדיפויות יתעדכן, ושחזור יחזיר אותה למקומה.\n\nשימוש כעת: {usage}",
    "clsui.priority.new_title": "עדיפות חדשה",
    "clsui.priority.edit_title": "עריכת עדיפות",
    "clsui.priority.view_title": "פרטי עדיפות",
    # ------------------------------------------------------------------ subjects
    "clsui.subject.intro": "נושאים מאורגנים בעץ: נושא ראשי, תת-נושאים ותתי-תתי-נושאים. שם נושא ייחודי בין "
    "נושאים באותה רמה. אפשר להעביר נושא, יחד עם כל תתי-הנושאים שלו, תחת נושא אחר.",
    "clsui.subject.empty_title": "עדיין לא הוגדרו נושאים",
    "clsui.subject.empty_hint": "נושאים מחלקים את העבודה לתחומי עניין, ואפשר לפרט אותם לתת-נושאים. "
    "הוסיפו נושא ראשי.",
    "clsui.subject.add_root": "נושא ראשי חדש",
    "clsui.subject.add_root_tip": "הוספת נושא ראשי חדש",
    "clsui.subject.add_child": "תת-נושא חדש",
    "clsui.subject.move": "העברה לנושא אחר",
    "clsui.subject.table": "עץ נושאים",
    "clsui.subject.archive_confirm": "להעביר את הנושא \"{name}\" לארכיון?\n\n"
    "רשומות שכבר משויכות אליו ימשיכו להציג אותו, אך לא ניתן יהיה לשייך אותו לרשומות חדשות. "
    "אפשר לשחזר אותו בכל עת.\n\nשימוש כעת: {usage}",
    "clsui.subject.archive_children": "תתי-הנושאים הפעילים שלו יועברו יחד איתו לארכיון (מספר: {count}).",
    "clsui.subject.new_title": "נושא חדש",
    "clsui.subject.edit_title": "עריכת נושא",
    "clsui.subject.view_title": "פרטי נושא",
    "clsui.subject.parent_label": "נושא אב",
    "clsui.subject.no_parent": "ללא נושא אב (נושא ראשי)",
    "clsui.subject.choose_parent_title": "בחירת נושא אב",
    "clsui.subject.choose_required": "יש לבחור נושא אב, או \"ללא נושא אב\".",
    "clsui.subject.move_intro": "בחרו את הנושא שתחתיו יופיע \"{name}\". "
    "הנושא יועבר יחד עם כל תתי-הנושאים שלו.",
    "clsui.subject.forbidden_tip": "לא ניתן להעביר נושא אל עצמו או אל אחד מתתי-הנושאים שלו.",
    "clsui.subject.forbidden_row": "{name} (לא זמין)",
    "clsui.subject.keep_parent": "הנושא האב הנוכחי (בארכיון): {path}",
    "clsui.subject.keep_parent_tip": "הנושא האב הנוכחי הועבר לארכיון. בחירה בשורה זו משאירה את הנושא תחתיו.",
    # ------------------------------------------------------------------ status labels
    "clsui.status.intro": "כל תווית מייצגת מצב ביצוע קבוע, מ\"טרם התחיל\" ועד \"בוטל\". אפשר לתת למצב כמה תוויות "
    "בשמות שונים, אך מצב הביצוע של תווית קיימת אינו משתנה. בכל מצב תווית אחת היא ברירת המחדל.",
    "clsui.status.empty_title": "עדיין לא הוגדרו תוויות מצב",
    "clsui.status.empty_hint": "תוויות מצב הן השמות שמוצגים לכל מצב ביצוע. הוסיפו תווית לכל אחד מהמצבים.",
    "clsui.status.add": "תווית חדשה",
    "clsui.status.add_tip": "הוספת תווית מצב חדשה",
    "clsui.status.table": "עץ תוויות מצב",
    "clsui.status.archive_confirm": "להעביר את התווית \"{name}\" לארכיון?\n\n"
    "משימות ופרויקטים שכבר מסומנים בה ימשיכו להציג אותה, אך לא ניתן יהיה לבחור בה ברשומות חדשות. "
    "אפשר לשחזר אותה בכל עת.\n\nשימוש כעת: {usage}",
    "clsui.status.default_moves": "זו ברירת המחדל של המצב. ברירת המחדל תעבור לתווית \"{name}\".",
    "clsui.status.new_title": "תווית מצב חדשה",
    "clsui.status.edit_title": "עריכת תווית מצב",
    "clsui.status.view_title": "פרטי תווית מצב",
    "clsui.status.col_state": "מצב ביצוע",
    "clsui.status.state_locked_hint": "מצב הביצוע נקבע בעת יצירת התווית ואינו ניתן לשינוי אחר כך.",
    "clsui.status.make_default": "קביעה כברירת המחדל של המצב",
    "clsui.status.set_default": "קביעה כברירת מחדל",
    "clsui.status.set_default_tip": "קביעת התווית שנבחרה כברירת המחדל של מצב הביצוע שלה",
    "clsui.status.default_badge": "ברירת מחדל",
    "clsui.status.default_first": "זו התווית הפעילה הראשונה של המצב, ולכן היא תהיה ברירת המחדל שלו.",
    "clsui.status.default_is_current": "זו ברירת המחדל של המצב. כדי להחליף אותה יש לקבוע תווית אחרת "
    "כברירת מחדל.",
    "clsui.status.default_archived": "תווית בארכיון אינה יכולה להיות ברירת מחדל.",
    "clsui.status.current_default": "ברירת המחדל הנוכחית של המצב: {name}",
    "clsui.status.no_labels": "אין תוויות פעילות במצב זה",
}
