"""Catalogs: the stages and cross-cutting folders that a task type offers, from a guide supplied by the owner.

A step chosen from a catalog stores a reference to its entry ("engineering_project/04"). The explanations (what is
done, which documents are needed, when to move on) are read from here and never copied into a workspace, so a
corrected text reaches old tasks too. Pure data and lookups: no Qt, no database.

The engineering catalog follows the owner's guide "שלבים ומשימות בפרויקט הנדסי". The short explanations of the
English abbreviations (the `note` of an Output) were written for the program and are for the owner to review.
"""

from __future__ import annotations

from typing import NamedTuple

from manager_ist import logic


class Output(NamedTuple):
    """A document or product of a stage."""

    abbr: str  # its English abbreviation ("SOW"), or "" when it has none
    name: str  # its Hebrew name
    note: str = ""  # a short Hebrew explanation, or when it is needed


class Entry(NamedTuple):
    """A stage of the work, or a cross-cutting folder (which is not a stage and not counted in the progress)."""

    code: str  # its number in the guide ("04"); also the start of its title
    name: str  # its Hebrew name
    english: str  # a short English name
    folder: bool
    does: str  # a stage: what is done; a folder: what is kept in it
    outputs: tuple[Output, ...]  # a stage: its documents and products (a folder has none)
    advance: str  # a stage: when to move on; a folder: when to open a task


class Note(NamedTuple):
    """Advice from the guide that belongs to some of its entries."""

    title: str
    text: str
    codes: tuple[str, ...]  # the entries it is shown with


class Catalog(NamedTuple):
    type_name: str  # the task type that offers it (one of the default types; an upgrade adds it to older workspaces)
    entries: tuple[Entry, ...]
    presets: tuple[tuple[str, tuple[str, ...]], ...]  # quick choices: (label, the stages they leave out)
    notes: tuple[Note, ...]


def _stage(code: str, name: str, english: str, does: str, outputs: tuple, advance: str) -> Entry:
    return Entry(code, name, english, False, does, tuple(Output(*o) for o in outputs), advance)


def _folder(code: str, name: str, english: str, keeps: str, when: str) -> Entry:
    return Entry(code, name, english, True, keeps, (), when)


ENGINEERING = "engineering_project"

CATALOGS = {
    ENGINEERING: Catalog(
        type_name="ניהול פרויקט",
        entries=(
            _stage(
                "01", "ייזום הפרויקט", "Initiation",
                "מגדירים איזו בעיה פותרים, מי המזמין ומה ייחשב להצלחה.",
                (("", "מסמך ייזום"), ("", "אומדן ראשוני של עלות ומשך הפרויקט")),
                "המזמין אישר את הצורך ואת המשאבים לאפיון.",
            ),
            _stage(
                "02", "אפיון ודרישות", "Requirements",
                "מתארים מי ישתמש במערכת, באילו תנאים ואילו ביצועים נדרשים.",
                (("URS", "מפרט דרישות משתמש", "מה המשתמש צריך שהמערכת תעשה"), ("", "תרחישי שימוש"),
                 ("", "רשימת אילוצים"), ("", "תקנים ודרישות בטיחות")),
                "המשתמש ואחראי ההנדסה הסכימו על הדרישות.",
            ),
            _stage(
                "03", "סקר שוק ובדיקת היתכנות", "Market & Feasibility",
                "משווים בין פיתוח פנימי, רכישה והתאמת מוצר קיים.",
                (("", "טבלת השוואת חלופות"),
                 ("RFI", "בקשת מידע מספקים", "כשחסר מידע על מה שקיים בשוק"),
                 ("PoC", "דוח הוכחת היתכנות", "כשיש ספק טכני אם הפתרון אפשרי")),
                "נבחרה חלופה ותועדו הסיבות לבחירה והסיכונים שנותרו.",
            ),
            _stage(
                "04", "מפרט ותוכנית עבודה", "Specification & Plan",
                "מגדירים מה יימסר, מי יבצע, מתי ואיך תיבדק כל דרישה.",
                (("", "מפרט מערכת"), ("SOW", "תכולת עבודה", "מה יימסר, מי יבצע ומתי"),
                 ("RTM", "טבלת מעקב דרישות", "כל דרישה והבדיקה שתאמת אותה"),
                 ("WBS", "חלוקה לחבילות עבודה", "פירוק העבודה לחלקים שאפשר לתכנן ולמדוד"),
                 ("", "לוח זמנים"), ("", "תקציב"), ("", "תוכנית אימות ותיקוף")),
                "המזמין אישר את התכולה, התוכנית ותנאי הקבלה.",
            ),
            _stage(
                "05", "רכש והתקשרויות", "Procurement",
                "מזמינים הצעות, בודקים התאמה לדרישות ובוחרים ספק. מדלגים אם אין רכש.",
                (("", "דרישת רכש"), ("RFP", "בקשה להצעת פתרון", "כשיש כמה דרכי מימוש"),
                 ("RFQ", "בקשה להצעת מחיר", "כשהמפרט כבר מוגדר"), ("", "טבלת השוואה"), ("", "החלטת בחירה"),
                 ("PO", "חוזה או הזמנת רכש", "ההתחייבות הכתובה מול הספק")),
                "הצדדים אישרו את המפרט, המועדים, המחיר ותנאי הקבלה.",
            ),
            _stage(
                "06", "תכן ראשוני – PDR", "Preliminary Design Review",
                "מתכננים את מבנה המערכת ואת הממשקים בין חלקיה.",
                (("", "תרשים מערכת"), ("", "חישובי היתכנות"),
                 ("ICD", "מפרט ממשקים", "איך חלקי המערכת מתחברים זה לזה"),
                 ("PDR", "חומרי סקר תכן ראשוני", "המצגת והחישובים לסקר")),
                "הצוות אישר מעבר לתכן מפורט ותיעד את הפערים לסגירה.",
            ),
            _stage(
                "07", "תכן מפורט – CDR", "Critical Design Review",
                "משלימים את פרטי התכנון ומאשרים גרסה לביצוע.",
                (("", "תיק תכן"), ("", "שרטוטים וחישובים"),
                 ("BOM", "רשימת חלקים וחומרים", "כל מה שצריך כדי לבנות"),
                 ("CDR", "חומרי סקר תכן מפורט", "המצגת והחישובים לסקר")),
                "יש גרסה מאושרת שעל פיה אפשר לבנות ולבדוק.",
            ),
            _stage(
                "08", "פיתוח, ייצור ואינטגרציה", "Development & Integration",
                "בונים או מקבלים את הרכיבים, משלבים אותם ובודקים את החיבורים.",
                (("", "רישום התצורה בפועל"), ("", "הוראות ייצור והרכבה", "לפי הצורך"),
                 ("", "רישומי בקרת איכות"), ("", "דוח שילוב מערכות")),
                "הרכיבים פועלים יחד והתצורה המיועדת לבדיקה מזוהה.",
            ),
            _stage(
                "09", "ניסויים ובדיקות", "Testing",
                "קובעים מראש את סף המעבר, בודקים את הביצועים ומתעדים תוצאות.",
                (("ATP", "נוהל בדיקות קבלה", "מה בודקים ומה סף המעבר, נקבע מראש"),
                 ("ATR", "דוח תוצאות", "מה יצא בבדיקות בפועל"), ("RTM", "טבלת מעקב דרישות מעודכנת"),
                 ("TRR", "סקר מוכנות לבדיקות", "לפי הצורך"),
                 ("FAT", "דוח קבלה במפעל", "לפי הצורך: בדיקות אצל הספק לפני המשלוח")),
                "הבדיקות עברו בהצלחה או שהחריגות אושרו ותועדו. נקבע מה ייבדק באתר.",
            ),
            _stage(
                "10", "התקנה וקבלה", "Installation & Acceptance",
                "מתקינים לפי הצורך ומוודאים עם המשתמש שהתוצר עונה לצורך בפועל.",
                (("", "דוח התקנה והרצה"), ("SAT", "דוח בדיקות קבלה באתר", "אם נדרש: בדיקות באתר אחרי ההתקנה"),
                 ("", "תיעוד תיקוף משתמש"), ("", "אישור קבלה")),
                "המזמין אישר קבלה וקבע מי מטפל בהסתייגויות שנותרו ומתי.",
            ),
            _stage(
                "11", "מסירה והטמעה", "Handover",
                "מעבירים למפעיל את המערכת, הידע והאחריות לתפעול.",
                (("", "תיק מערכת כפי שנמסרה"), ("", "הוראות הפעלה ותחזוקה"), ("", "תיעוד הדרכה"),
                 ("", "תנאי אחריות ושירות"), ("", "פרוטוקול מסירה")),
                "הגורם המפעיל אישר מה קיבל ומי נותן תמיכה.",
            ),
            _stage(
                "12", "סיכום וסגירת הפרויקט", "Closure",
                "משווים את התוצאה ליעדים וסוגרים התחייבויות מול המזמין והספקים.",
                (("", "דוח סיום"), ("", "סיכום תקציבי"), ("", "לקחים"), ("", "אישור סגירה"),
                 ("", "רשימת מסמכים סופיים")),
                "הפרויקט נסגר באישור המזמין. לכל התחייבות שנותרה יש אחראי ומועד.",
            ),
            _folder(
                "00", "בקרת משימות, לוחות זמנים, תקציב וסיכונים", "Project Control",
                "רשימת משימות ואחראים, לוח זמנים מעודכן, תקציב מול ביצוע, סיכונים ודוחות התקדמות.",
                "לפי שגרת הבקרה, למשל לעדכן את תחזית העלות או לטפל באיחור באבן דרך.",
            ),
            _folder(
                "13", "סיכומי דיונים", "Meeting Minutes",
                "קובץ אחד לכל דיון, עם מזהה, תאריך, משתתפים, החלטות והפניות לשלבים הקשורים.",
                "כשנדרש להכין או לאשר סיכום, או כשהדיון הוביל לפעולה מוגדרת.",
            ),
            _folder(
                "14", "ניהול שינויים וחריגות", "Change Control",
                "בקשות שינוי, ניתוח השפעה, אישורים ודוחות אי־התאמה ובדיקות חוזרות.",
                "כשיש שינוי או חריגה שצריך לבדוק, לאשר, לתקן או לאמת.",
            ),
            _folder(
                "15", "התכתבויות", "Correspondence",
                "דוא״ל, מכתבים והבהרות של המזמין או הספק.",
                "רק אם נדרשת פעולה, למשל לקבל מהספק מפרט מתוקן.",
            ),
            _folder(
                "16", "ארכיון ומסמכים ישנים", "Archive",
                "גרסאות שהוחלפו, טיוטות ישנות ומסמכים שבוטלו. שומרים את התאריך ומספר הגרסה.",
                "אין משימה קבועה. משאירים את הגרסה התקפה בתיקיית השלב.",
            ),
        ),
        presets=(("פרויקט מלא", ()), ("בלי רכש", ("05",)), ("רכישת מוצר מדף", ("06", "07"))),
        notes=(
            Note(
                "בחירת השלבים",
                "בוחרים את השלבים והמסמכים לפי אופי הפרויקט, דרישות המזמין, הנהלים והחוזה. ברכישת מוצר מדף "
                "ייתכן שאפשר לדלג על סקרי התכן ועל תיעוד הייצור הפנימי. בפרויקט קטן אפשר לרכז כמה תוצרים "
                "במסמך אחד.",
                (),
            ),
            Note(
                "מתי פונים לספקים?",
                "מבקשים מידע (RFI) כשעדיין לומדים את השוק. מבקשים הצעת פתרון (RFP) כשיש כמה דרכי מימוש, והצעת "
                "מחיר (RFQ) כשהמפרט כבר מוגדר. אם העבודה פנימית, אפשר לשלב את תכולת העבודה בתוכנית הפרויקט.",
                ("03", "05"),
            ),
            Note(
                "איפה שומרים מסמכי סקר?",
                "את המצגת והחישובים שומרים בתיקיית השלב. את סיכום הדיון שומרים פעם אחת בתיקייה 13 ומקשרים "
                "אליו מכל שלב שההחלטה נוגעת לו. את המשימות מהדיון משייכים לשלב שבו יבוצעו.",
                ("06", "07", "13"),
            ),
        ),
    ),
}  # fmt: skip


def reference(catalog: str, item: Entry) -> str:
    """What a step stores to remember the entry it came from."""
    return f"{catalog}/{item.code}"


def entry(ref: str) -> Entry | None:
    """The entry a step's reference points to; None for a step typed by hand or an entry that is gone."""
    catalog, _, code = (ref or "").partition("/")
    found = CATALOGS.get(catalog)
    return next((e for e in found.entries if e.code == code), None) if found else None


def title(item: Entry) -> str:
    """The title a step gets when it is chosen: its number and its name."""
    return f"{item.code} {item.name}"


def folder_name(item: Entry) -> str:
    """The name of the folder an entry gets on disk and in the formats library: its number, an underscore and its
    name ("04_מפרט ותוכנית עבודה"), so that the folders of a project sort in the order of the guide."""
    return f"{item.code}_{logic.safe_folder_name(item.name, 60)}"


def notes(ref: str) -> list[Note]:
    """The advice of the guide that belongs to the entry `ref` points to."""
    catalog, _, code = (ref or "").partition("/")
    found = CATALOGS.get(catalog)
    return [note for note in found.notes if code in note.codes] if found else []
