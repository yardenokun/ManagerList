"""Developer tool: builds a clearly FICTIONAL demo workspace for screenshots and manual testing.

    python tools/make_demo_workspace.py <parent_dir>

Everything is invented (names, projects, tasks). Dates are relative to today (4 months back to 2 months ahead)
and the random choices are seeded, so every run produces the same demo. Never imported by the application.
"""

import random
import sys
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from researchmanager.repo import Repo, UserError  # noqa: E402
from researchmanager.workspace import Workspace, create_workspace  # noqa: E402

DEMO_NAME = "סביבת עבודה לדוגמה (נתונים מדומים)"
SEED = 20260101
DEMO_FOLDERS = "C:\\ResearchManagerDemo"  # does not exist: shows the "folder not found" message when opened

BRANCHES = ("ענף חומרים מתקדמים", "ענף מערכות חישוב", "ענף ניסויים ומעבדות")
DEPARTMENTS = ("מחלקת אלקטרו־אופטיקה", "מחלקת מכניקה", "מחלקת תוכנה", "מחלקת כימיה", "מחלקת רכש ולוגיסטיקה")
GROUPS = ("קבוצת לייזרים", "קבוצת חיישנים", "קבוצת מידול", "קבוצת אפיון", "קבוצת תשתיות", "קבוצת בקרת איכות")

# name, branch, department, group (indexes into the lists above; None = not assigned at that level)
PEOPLE = (
    ("דנה אלון", 0, 0, 0), ("יואב ברק", 0, 0, 1), ("מיכל גבע", 0, 3, 3), ("נועם דרור", 1, 2, 2),
    ("הילה זמיר", 1, 2, 2), ("אורי חן", 1, 1, 4), ("רותם טל", 2, 0, 1), ("שירן יובל", 2, 3, 3),
    ("עומר כפיר", 2, 1, 4), ("ליאור לביא", 0, 4, 5), ("תמר מגן", 1, None, None), ("אלון נחום", None, 4, 5),
    ("מאיה סער", 2, None, 5), ("איתי פלד", None, None, None),
)  # fmt: skip

# name, folder
PROJECTS = (
    ("פרויקט אורון - מקור לייזר יציב", DEMO_FOLDERS + "\\Oron"),
    ("פרויקט גל - ציפויים לעדשות", DEMO_FOLDERS + "\\Gal"),
    ("פרויקט שחר - מערכת בקרה חדשה", DEMO_FOLDERS + "\\Shahar"),
    ("פרויקט נחל - מידול תרמי", DEMO_FOLDERS + "\\Nahal"),
    ("תחזוקה שוטפת של המעבדה", ""),
)

# subject, subtopics, task types used for it, index of its project, task titles
SUBJECTS = (
    (
        "אופטיקה ולייזרים", ("לייזרי סיבים", "אופטיקה אדפטיבית", "כיול ויישור"), ("מחקר ופיתוח", "פיתוח הנדסי"), 0,
        ("יישור קרן בשולחן האופטי הראשי", "החלפת מראה בתהודה של הלייזר", "מדידת פרופיל קרן לפני ואחרי המגדל",
         "כיול מד ההספק האופטי", "בדיקת איבוד הולכה בסיב חדש", "תכנון מערך מדידה לאופטיקה אדפטיבית",
         "בדיקת יציבות הלייזר לאורך 24 שעות", "עדכון נוהל בטיחות לייזרים", "סקירת ספרות על מגברי סיבים",
         "הרכבת קו קרן שני", "בדיקת קיטוב אחרי המפצל", "סיכום תוצאות שלב ההרכבה",
         "מדידת רעש יחסי (RIN) של המקור"),
    ),
    (
        "חומרים וציפויים", ("ציפויים דקים", "אפיון חומרים"), ("מחקר ופיתוח", "ניהול ניסויים"), 1,
        ("הכנת סדרת דגימות עם ציפוי אנטי־השתקפות", "מדידת עובי שכבה בשיטת XRD", "בדיקת הדבקות של ציפוי על זכוכית",
         "אפיון חספוס פני שטח במיקרוסקופ", "השוואת שלושה חומרי מצע", "ניתוח תוצאות בדיקת עמידות לחום",
         "תכנון ניסוי הזדקנות מואצת", "עדכון מאגר הדגימות במעבדה", "בדיקת ניקיון חדר נקי לפני הציפוי",
         "כיול מכשיר מדידת עובי", "הכנת מצגת תוצאות לסקירה פנימית", "ריכוז נתוני ספקים של חומרי גלם",
         "בדיקת התאמה של דבק אופטי"),
    ),
    (
        "מערכות בקרה", ("בקרת מנועים", "עיבוד אותות", "ממשק משתמש"), ("פיתוח הנדסי", "מחקר חישובי"), 2,
        ("כתיבת בקר PID לציר ההזזה", "עדכון קושחת בקר PLC", "בדיקת חיבור USB 3.0 למצלמה",
         "ניתוח נתוני FFT של אות החיישן", "סינון רעש במדידת מתח", "תכנון מסך ניהול למערכת המדידה",
         "בדיקת תגובת המנוע בעומס", "תיעוד פרוטוקול התקשורת בין הבקר למחשב", "הוספת התראה על חריגת טמפרטורה",
         "בדיקות קבלה למערכת הבקרה", "ייצוא נתוני מדידה לקובץ CSV", "החלפת כרטיס רכישת נתונים",
         "כתיבת בדיקות אוטומטיות לתוכנת הבקרה"),
    ),
    (
        "מידול וסימולציה", ("סימולציה נומרית", "ניתוח סטטיסטי"), ("מחקר חישובי", "מחקר ופיתוח"), 3,
        ("בניית מודל תרמי של בית הלייזר", "השוואת המודל לתוצאות המדידה", "ניתוח רגישות לפרמטרי הקרן",
         "הרצת סימולציית פיזור אור", "כתיבת סקריפט Python לעיבוד נתונים", "בדיקת התכנסות הרשת במודל",
         "ניתוח סטטיסטי של סדרת המדידות", "הערכת אי־ודאות במדידת ההספק", "סקירת תוכנות סימולציה מתאימות",
         "הכנת גרפים לדוח הרבעוני", "תיקוף המודל מול נתוני שדה", "אופטימיזציה של גיאומטריית העדשה",
         "תיעוד הנחות המודל"),
    ),
    (
        "ניסויים ומעבדה", ("תכנון ניסוי", "מדידות שדה"), ("ניהול ניסויים",), 0,
        ("ניסוי יציבות ארוך טווח של המקור", "ניסוי השוואת שני גלאים", "מדידת תגובת החיישן בטמפרטורות שונות",
         "ניסוי כיול בשדה פתוח", "בדיקת חזרתיות של מערך המדידה", "ניסוי מדידת פיזור אטמוספרי",
         "הכנת המעבדה לניסוי החודשי", "ניסוי חשיפה לקרינה מבוקרת", "תיעוד ניסוי מספר 12",
         "מדידות שדה באתר הבדיקה", "ניסוי בדיקת איטום המארז", "ניסוי אימות של הנוהל החדש",
         "בדיקת ציוד לפני יציאה למדידות"),
    ),
    (
        "רכש ולוגיסטיקה", ("ספקים", "ציוד מעבדה", "תחזוקה"), ("רכש", "תחזוקה", "מנהלה"), 4,
        ("הזמנת מראות ועדשות מהספק", "קבלת הצעות מחיר למד הספק החדש", "מעקב אחר משלוח הסיבים האופטיים",
         "תחזוקה שנתית למערכת הקירור", "בדיקת מלאי חומרים מתכלים", "הזמנת שולחן אופטי נוסף",
         "חידוש רישיון תוכנת הסימולציה", "תיאום כיול חיצוני למכשירים", "החלפת מסננים במעבדה",
         "עדכון רשימת ספקים מאושרים", "הזמנת ציוד מגן אישי", "בדיקת חשבוניות לרבעון האחרון",
         "תיקון דלת חדר הניסויים"),
    ),
)  # fmt: skip
GENERAL_TASKS = (("הכנת סיכום שבועי לראש הצוות", "תיעוד ודוחות"), ("השלמת הכשרת בטיחות שנתית", "משימה אישית"))
STEP_TITLES = ("הכנה", "ביצוע", "בדיקה", "סיכום", "העברה לאישור")

# One entry per task, cycled: every status kind appears, open kinds more often than closed ones.
KIND_CYCLE = (
    "done", "in_progress", "not_started", "done", "in_progress", "waiting", "not_started", "done", "blocked",
    "in_progress", "not_started", "done", "in_progress", "waiting", "not_started", "done", "in_progress",
    "blocked", "not_started", "cancelled",
)  # fmt: skip


def _add_structure(repo: Repo) -> tuple[list[dict], list[int]]:
    """Organisation, people, subjects and projects. Returns (people with their units, project ids)."""
    branches = [repo.add_item("branch", n) for n in BRANCHES]
    departments = [repo.add_item("department", n) for n in DEPARTMENTS]
    groups = [repo.add_item("grp", n) for n in GROUPS]

    def unit(ids: list[int], index: int | None) -> int | None:
        return None if index is None else ids[index]

    people = []
    for name, b, d, g in PEOPLE:
        fields = {
            "branch_id": unit(branches, b),
            "department_id": unit(departments, d),
            "group_id": unit(groups, g),
        }
        people.append({"id": repo.add_person(name, **fields), **fields})
    projects = [repo.add_item("project", name, folder=folder) for name, folder in PROJECTS]
    return people, projects


def _dates(rng: random.Random, today: date, kind: str, warn_days: int) -> dict:
    """The five task dates (ISO text or None) for one task, relative to today."""
    closed = kind in ("done", "cancelled")
    case = "closed" if closed else rng.choices(("overdue", "soon", "ok", "none"), weights=(3, 3, 5, 2))[0]
    if case == "closed":
        due = today + timedelta(days=rng.randint(-120, 5))
    elif case == "overdue":
        due = today - timedelta(days=rng.randint(1, 110))
    elif case == "soon":
        due = today + timedelta(days=rng.randint(0, warn_days))
    elif case == "ok":
        due = today + timedelta(days=rng.randint(warn_days + 1, 60))
    else:
        due = None
    received = min((due or today) - timedelta(days=rng.randint(14, 70)), today)
    start = None if kind == "not_started" else min(received + timedelta(days=rng.randint(0, 10)), today)
    original = due - timedelta(days=rng.randint(3, 21)) if due and rng.random() < 0.25 else None  # postponed
    completed = None
    if kind == "done":
        completed = min(today, due + timedelta(days=rng.randint(-12, 6))) if due else today
    return {
        "received_date": received.isoformat(),
        "start_date": start.isoformat() if start else None,
        "original_due": original.isoformat()
        if original
        else None,  # None: the first current deadline is kept
        "current_due": due.isoformat() if due else None,
        "completed_date": completed.isoformat() if completed else None,
    }


def _steps(rng: random.Random, kind: str, titles: list[str]) -> list[dict]:
    """Steps with a done-count that fits the status (done tasks: all done; not started: none)."""
    n = len(titles)
    if kind == "done":
        done = n
    elif kind == "not_started":
        done = 0
    elif kind == "cancelled":
        done = rng.randint(0, n // 2)
    else:
        done = rng.randint(1, n - 1)
    return [{"title": t, "done": i < done} for i, t in enumerate(titles)]


def _add_tasks(repo: Repo, rng: random.Random, today: date, people: list[dict], projects: list[int]) -> None:
    status_ids = {s["kind"]: s["id"] for s in repo.list_items("status")}
    type_ids = {t["name"]: t["id"] for t in repo.list_items("task_type")}
    priority_ids = [p["id"] for p in repo.list_items("priority")]
    warn_days = repo.warn_days()

    # (title, type name, subject id, subtopic id, project id)
    plan = []
    for subject, subtopics, types, project_index, titles in SUBJECTS:
        subject_id = repo.add_item("subject", subject)
        subtopic_ids = [repo.add_subtopic(subject_id, s) for s in subtopics]
        for i, title in enumerate(titles):
            type_name = types[i % len(types)]
            subtopic_id = subtopic_ids[i % len(subtopic_ids)]
            plan.append((title, type_name, subject_id, subtopic_id, projects[project_index]))
    plan += [(title, type_name, None, None, None) for title, type_name in GENERAL_TASKS]
    rng.shuffle(plan)  # neighbouring task numbers should not all belong to one subject

    closed_ids = []
    for i, (title, type_name, subject_id, subtopic_id, project_id) in enumerate(plan):
        kind = KIND_CYCLE[i % len(KIND_CYCLE)]
        responsible = rng.choice(people) if i % 16 != 5 else None  # a few tasks have nobody responsible yet
        others = [p["id"] for p in people if p is not responsible]
        data = {
            "title": title,
            "description": f"תיאור לדוגמה למשימה: {title}." if i % 4 == 0 else "",
            "notes": "הערה לדוגמה: נדרש תיאום עם הצוות לפני הביצוע." if i % 7 == 0 else "",
            "folder": PROJECTS[0][1] + "\\משימות" if i % 16 == 0 else "",
            "type_id": type_ids[type_name],
            "subject_id": subject_id,
            "subtopic_id": subtopic_id,
            "project_id": project_id,
            "issuer_id": rng.choice(others) if i % 11 != 3 else None,
            "responsible_id": responsible["id"] if responsible else None,
            "priority_id": rng.choices(priority_ids, weights=(1, 3, 5, 2))[0] if i % 20 != 9 else None,
            "status_id": status_ids[kind],
            **_dates(rng, today, kind, warn_days),
        }
        if responsible:  # the task belongs to the responsible person's organisational units
            data.update({k: responsible[k] for k in ("branch_id", "department_id", "group_id")})
        step_titles = repo.type_steps(type_ids[type_name]) or (
            list(STEP_TITLES[: rng.randint(2, 5)]) if rng.random() < 0.4 else []
        )
        participants = rng.sample(others, rng.choice((0, 0, 1, 1, 2, 3)))
        task_id = repo.save_task(data, participants, _steps(rng, kind, step_titles) if step_titles else [])
        # created_at follows the received date, so the "oldest first" urgency rule has something to sort by
        repo.conn.execute(
            "UPDATE task SET created_at = ? WHERE id = ?", (data["received_date"] + "T09:00:00", task_id)
        )
        if kind in ("done", "cancelled"):
            closed_ids.append(task_id)
    for task_id in closed_ids[:4]:
        repo.set_task_archived(task_id, True)


def build(parent_dir: str, name: str = DEMO_NAME) -> Workspace:
    """Create `<parent_dir>/<name>` and fill it with fictional data. Returns the open workspace."""
    ws = create_workspace(parent_dir, name)
    rng = random.Random(SEED)
    with ws.repo.transaction():
        people, projects = _add_structure(ws.repo)
        _add_tasks(ws.repo, rng, date.today(), people, projects)
    return ws


def main(argv: list[str]) -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if len(argv) != 2:
        print("usage: python tools/make_demo_workspace.py <parent_dir>")
        return 2
    try:
        ws = build(argv[1])
    except UserError as e:
        print(e)
        return 1
    print(f"demo workspace created: {ws.folder}")
    ws.close()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
