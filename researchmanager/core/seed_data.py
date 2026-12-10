"""Hebrew default configuration, as plain data (no logic): what ``core/seed.py`` puts into a new workspace.

Every row has a stable *template key* (an ASCII identifier, never shown to users). ``core/seed.py`` derives the
row's ``uid`` from ``(kind, key)``, which is how "restore defaults" finds the built-in row again after the user
renamed, recoloured or archived it. The Hebrew names below are DATA, not UI text: they are what the user starts
with, and the user may change every one of them.

Configuration only: nothing here describes a project, task, person, finding or approval.

The two built-in workflow templates are not here: they are safe-YAML files in ``resources/templates/`` (see
``seed.TEMPLATE_STEMS``). A work type's custom fields are not part of the workflow format, so they live here.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Final

# --------------------------------------------------------------------------------------------- classification

# (template key, Hebrew name, colour). The list order is the display order.
CATEGORIES: Final[tuple[tuple[str, str, str], ...]] = (
    ("research_dev", "מחקר ופיתוח", "#4338ca"),
    ("development", "פיתוח", "#175cd3"),
    ("experiments", "ניסויים", "#0e7490"),
    ("computation", "חישובים", "#6d28d9"),
    ("purchasing", "רכש", "#b45309"),
    ("equipment", "ציוד", "#475569"),
    ("maintenance", "תחזוקה", "#a16207"),
    ("management", "ניהול", "#0f766e"),
    ("documentation", "תיעוד", "#0369a1"),
    ("meetings", "פגישות", "#be185d"),
    ("training", "הכשרה", "#15803d"),
    ("personal", "אישי", "#7c3aed"),
    ("other", "אחר", "#64748b"),
)

# Rank 1 is the most urgent; the list order is the rank order.
PRIORITIES: Final[tuple[tuple[str, str, str], ...]] = (
    ("urgent", "דחוף", "#b42318"),
    ("high", "גבוהה", "#c2410c"),
    ("medium", "בינונית", "#175cd3"),
    ("low", "נמוכה", "#64748b"),
)

# The key of a status label is the execution state it maps to (``core.constants.STATES``): exactly one default
# label per state, and the label of a state never changes its meaning.
STATUS_LABELS: Final[tuple[tuple[str, str, str], ...]] = (
    ("not_started", "טרם התחיל", "#64748b"),
    ("in_progress", "בביצוע", "#175cd3"),
    ("waiting", "בהמתנה", "#b7791f"),
    ("blocked", "חסום", "#b42318"),
    ("on_hold", "מוקפא", "#0e7490"),
    ("completed", "הושלם", "#18794e"),
    ("cancelled", "בוטל", "#475569"),
)


# --------------------------------------------------------------------------------------------- work types


@dataclass(frozen=True)
class ChoiceSeed:
    """One option of a choice field (``key`` is the stable machine key)."""

    key: str
    label: str
    color: str | None = None


@dataclass(frozen=True)
class FieldSeed:
    """One typed custom field. ``rules`` is the validation vocabulary of ``worktypes`` (min/max/max_length)."""

    key: str
    label: str
    data_type: str
    help: str
    unit: str | None = None
    rules: dict[str, object] | None = None
    choices: tuple[ChoiceSeed, ...] = ()


@dataclass(frozen=True)
class WorkTypeSeed:
    """A built-in work type and the workflow template it starts with (``template`` is the YAML file stem)."""

    key: str
    name: str
    description: str
    template: str
    color: str
    icon: str
    applies_task: bool = False
    applies_project: bool = False
    applies_subproject: bool = False
    category_key: str | None = None  # template key of the default category, if any
    fields: tuple[FieldSeed, ...] = field(default=())


EXPERIMENT_OUTCOME_CHOICES: Final[tuple[ChoiceSeed, ...]] = (
    ChoiceSeed("success", "הושלם בהצלחה", "#18794e"),
    ChoiceSeed("incomplete", "לא הושלם", "#64748b"),
    ChoiceSeed("inconclusive", "לא חד-משמעי", "#b7791f"),
    ChoiceSeed("failed", "נכשל", "#b42318"),
)

# Spec section 10, "Built-in editable example". Everything is optional: a stage of the workflow demands a field
# only where it truly needs it (see experiments.yaml). The outcome of the experiment is a field of its own, apart
# from the execution state of the task. Equipment is free text: a fixed list would be an invented inventory, and
# equipment as managed resources arrives with the resource model.
EXPERIMENT_FIELDS: Final[tuple[FieldSeed, ...]] = (
    FieldSeed("experiment_id", "מזהה ניסוי", "text", "קוד קצר וייחודי לניסוי, כפי שמקובל במעבדה.",
              rules={"max_length": 60}),
    FieldSeed("research_question", "שאלת מחקר", "longtext", "השאלה שהניסוי נועד לענות עליה."),
    FieldSeed("objective", "מטרה / השערה", "longtext", "מטרת הניסוי, או ההשערה שהוא בודק."),
    FieldSeed("protocol_version", "גרסת פרוטוקול", "text", "גרסת הפרוטוקול שלפיה מבצעים את הניסוי."),
    FieldSeed("materials", "דגימות וחומרים", "longtext", "הדגימות והחומרים שבשימוש, כולל מקורם ומספרי אצווה."),
    FieldSeed("variables", "משתנים ותנאים", "longtext", "המשתנים הנבדקים, משתני הבקרה ותנאי הניסוי."),
    FieldSeed("equipment", "ציוד", "text", "הציוד והמכשור שבשימוש. אפשר לפרט כמה פריטים."),
    FieldSeed("operator", "מבצע הניסוי", "person", "מי שמבצע את הניסוי בפועל."),
    FieldSeed("repetitions", "מספר חזרות", "number", "כמה פעמים חוזרים על הניסוי או על המדידה.",
              unit="חזרות", rules={"min": 1}),
    FieldSeed("run_date", "תאריך ביצוע", "date", "היום שבו בוצע הניסוי. בניסוי ארוך: יום ההתחלה."),
    FieldSeed("acceptance_criteria", "קריטריוני קבלה", "longtext", "התנאים שבהם התוצאה נחשבת תקינה או מוצלחת."),
    FieldSeed("raw_data_link", "קישור לנתונים גולמיים", "resource", "הפניה לקובץ או לתיקייה של הנתונים הגולמיים."),
    FieldSeed("results", "תוצאות", "longtext", "התוצאות שהתקבלו, כפי שנמדדו וללא פרשנות."),
    FieldSeed("deviations", "סטיות", "longtext", "סטיות מהפרוטוקול או מהתכנון, ואירועים חריגים."),
    FieldSeed("conclusions", "מסקנות", "longtext", "המסקנות מהתוצאות ביחס למטרה ולקריטריונים."),
    FieldSeed("reviewer", "בודק", "person", "מי שבודק ומאמת את התוצאות."),
    FieldSeed("outcome", "תוצאת הניסוי", "choice",
              "תוצאת הניסוי עצמו. היא נפרדת ממצב הביצוע של המשימה: ניסוי שנכשל יכול להיות משימה שהושלמה.",
              choices=EXPERIMENT_OUTCOME_CHOICES),
)

WORK_TYPES: Final[tuple[WorkTypeSeed, ...]] = (
    WorkTypeSeed(
        key="experiments",
        name="ניהול ניסויים",
        description=(
            "סוג לניהול ניסוי מדעי או הנדסי: שדות לתיעוד השאלה, הפרוטוקול, החומרים, התוצאות והמסקנות, "
            "ותהליך בן שמונה שלבים. תוצאת הניסוי נשמרת בנפרד ממצב הביצוע של המשימה. "
            "הכול ניתן לעריכה, ואפשר גם לבנות סוגים חדשים."
        ),
        template="experiments",
        color="#0e7490",
        icon="flask",
        applies_task=True,
        applies_project=True,
        applies_subproject=True,
        category_key="experiments",
        fields=EXPERIMENT_FIELDS,
    ),
    WorkTypeSeed(
        key="lifecycle7",
        name="מחזור חיי פרויקט",
        description=(
            "סוג לפרויקט מקצה לקצה בשבעה שלבים, מגילוי ותיאום פנימי ועד השקה, העברה וסגירה. "
            "זו תבנית ניתנת לעריכה ולא תהליך חובה: בעבודה פנימית אפשר לדלג על שלבי הרכש וההתקשרות. "
            "בלי שדות מותאמים; אפשר להוסיף."
        ),
        template="lifecycle7",
        color="#4338ca",
        icon="timeline",
        applies_project=True,
        applies_subproject=True,
    ),
)
