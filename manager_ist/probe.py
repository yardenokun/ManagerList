"""Shared-folder probe (stage 1.0): finds out, before anything is built, whether a shared board can work on the
organisation's file server, and writes a Hebrew report for the owner and for IT.

Four suites: 1 permissions and the board folder, 2 speed with 2,000 small files, 3 how soon a file made on one PC
is seen on another (ping-pong), 4 a write loop for the cable-pull drill. Everything here runs in a worker thread
(or in `Manager-ist.exe --probe`, which has no window): it never touches Qt objects or the sqlite connection and
remembers no path. The report is saved only where the user says (the dialog's save button, `--out`); a console-less
`--probe` run without `--out` keeps a copy under %LOCALAPPDATA%\\Manager-ist. It writes only small test files, where
the user points it; the server is reached through ordinary Windows file calls (`winfile`), and every call goes
through `winfile.attempt` so a dead server costs a time limit and not a frozen run.
"""

from __future__ import annotations

import argparse
import os
import re
import secrets
import signal
import sys
import threading
import time
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from typing import NoReturn

from manager_ist import APP_NAME, VERSION, winfile
from manager_ist.winfile import attempt

SUITE_NAMES = {
    1: "הרשאות ותיקיית הלוח",
    2: "קצב ועומס",
    3: "נראות בין שני מחשבים",
    4: "יומן כתיבה לבדיקת ניתוק",
}
ROLES = ("start", "answer")  # suite 3: the PC that starts the ping-pong, the PC that answers

PASS, FAIL, PARTIAL, SKIP, INFO = "עבר", "נכשל", "נבדק חלקית", "לא נבדק", "מידע"
PAYLOAD_SIZE = 450  # about the size of one saved task
POLL = 0.2  # seconds between two looks at a folder in suite 3
TICK = 1.0  # seconds between two files of the write loop (suite 4)
STALL = 5.0  # a write call that blocks this long means the network really stopped for a while
NETWORK_DOWN = (winfile.UNAVAILABLE, winfile.TIMEOUT)  # what a dropped connection gives: a denial or a full disk is not
MAX_PATH = 260  # Windows refuses a file path this long, and a folder path 12 shorter, unless long paths are on
# PROPOSED go / no-go limits, to be confirmed with IT: warm listing of 2,000 names, 200 files read by 8 threads, p95 one-way
LIMIT_SCAN, LIMIT_READ, LIMIT_VISIBLE = 1.0, 10.0, 30.0


@dataclass
class Check:
    suite: int  # 0 = the decision section
    status: str
    title: str
    detail: str = ""


class Run:
    """One probe run: the checks so far, the numbers the decision needs, progress and cancel."""

    def __init__(self, progress: Callable[[str], None] | None, cancel: threading.Event | None):
        self.checks: list[Check] = []
        self.facts: dict[str, object] = {}
        self.suite = 0
        self.cancel = cancel or threading.Event()
        self._progress = progress or (lambda text: None)

    def add(self, status: str, title: str, detail: str = "") -> None:
        self.checks.append(Check(self.suite, status, title, detail))

    def say(self, text: str) -> None:
        self._progress(text)

    @property
    def stopped(self) -> bool:
        return self.cancel.is_set()


# ------------------------------------------------------------------------------------------------ small helpers


def _ltr(text) -> str:
    """Text wrapped in Unicode isolates so a path, SID or name keeps its order inside Hebrew (display only)."""
    return f"⁦{text}⁩"


def _sec(seconds: float) -> str:
    return f"{seconds:.3f} שניות" if seconds < 10 else f"{seconds:.1f} שניות"


def _n(n: int, one: str, many: str) -> str:
    """Hebrew count: `one` ('פריט אחד') for exactly 1, otherwise the number and `many` ('5 פריטים')."""
    return one if n == 1 else f"{n} {many}"


def _host_user() -> tuple[str, str]:
    """Computer and account name from the environment (platform.node would open a socket)."""
    return os.environ.get("COMPUTERNAME", "?"), os.environ.get("USERNAME", "?")


def _folder_name() -> str:
    """The name of the folder this PC and user write into: <computer>-<user>."""
    return re.sub(r"[^\w.-]", "_", "-".join(_host_user()))


def _stamp() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S")


_READING = {
    winfile.DENIED: "אין לך הרשאת קריאה בתיקייה הזו. יש לפנות למנהל המערכת.",
    winfile.CREDENTIALS: "בעיית זיהוי מול השרת: שם משתמש או סיסמה שגויים, או חשבון חסום.",
    winfile.MISSING: "התיקייה או הקובץ לא נמצאו. ייתכן שהנתיב שגוי, שהם נמחקו, או שאין לך הרשאה אליהם.",
    winfile.UNAVAILABLE: "שרת הקבצים אינו זמין כרגע.",
    winfile.IN_USE: "המשאב בשימוש בתהליך אחר ואינו זמין כרגע.",
    winfile.FULL: "אין מקום פנוי בשרת, או שמכסת האחסון נוצלה.",
    winfile.TIMEOUT: "שרת הקבצים לא הגיב בזמן.",
    winfile.UNKNOWN: "שגיאה בלתי צפויה בגישה לשרת.",
}
_WRITING = {  # what differs when the action was a write; the row title says which action
    winfile.DENIED: "הפעולה נדחתה: אין לך הרשאה לבצע אותה בתיקייה הזו. יש לפנות למנהל המערכת.",
    winfile.MISSING: "יעד הכתיבה לא נמצא.",
    winfile.IN_USE: "הקובץ בשימוש בתהליך אחר (ייתכן שתוכנת אנטי-וירוס סורקת אותו).",
    winfile.FULL: "אין מקום פנוי לכתיבה בשרת, או שמכסת האחסון נוצלה.",
}
_VIEWER = "אין לך הרשאת כתיבה בתיקייה הזו, ולכן אפשר רק לצפות בה. כדי לערוך יש לפנות למנהל המערכת."


def _failure(code: int, writing: bool = False) -> str:
    """The Hebrew sentence for a failed call, from its Win32 code (the code is added for the IT reader)."""
    kind = winfile.classify(code)
    text = (_WRITING if writing else _READING).get(kind) or _READING[kind]
    return text if code in (winfile.TIMED_OUT, winfile.NO_CODE) else f"{text} (קוד Win32 {code})"


def _payload(tag: str) -> bytes:
    """A small, distinct file body: a header line, filler, and a final CRLF."""
    head = f"manager-ist probe,{tag},{secrets.token_hex(8)}\r\n".encode("ascii")
    return head + b"." * (PAYLOAD_SIZE - len(head) - 2) + b"\r\n"


def _create(path: str, data: bytes) -> None:
    """Creates a NEW file under its final name, writes, flushes to the server and closes (the steps of a real save)."""
    with winfile.FileHandle(path, winfile.GENERIC_WRITE, disposition=winfile.CREATE_NEW,
                            flags=winfile.WRITE_THROUGH, share=1) as handle:  # fmt: skip
        handle.write(data)
        handle.flush()


def _read(path: str, unbuffered: bool = False) -> bytes:
    flags = winfile.NO_BUFFERING if unbuffered else 0
    with winfile.FileHandle(path, winfile.GENERIC_READ, flags=flags) as handle:
        return handle.read()


def _names(folder: str) -> set[str]:
    with os.scandir(folder) as entries:
        return {entry.name for entry in entries}


def _look(folder: str) -> set[str] | None:
    """One listing for a polling loop, under a time limit; None when it failed (the next look decides)."""
    return attempt(lambda: _names(folder)).value


def _remove(path: str) -> None:
    os.rmdir(path) if os.path.isdir(path) else os.remove(path)


def _delete_folder(folder: str) -> None:
    for name in _names(folder):
        os.remove(os.path.join(folder, name))
    os.rmdir(folder)


def _percentile(values: list[float], share: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(share * len(ordered)))]


# ------------------------------------------------------------------------------------------------ suite 1


def suite_folder(run: Run, folder: str) -> None:
    """Identity, reading, the write dry run against a real create, the hardening of the folder, the share settings."""
    run.suite = 1
    host, user = _host_user()
    run.say("בודק זהות ונתיב")
    sid = attempt(winfile.user_sid)
    account = os.environ.get("USERDOMAIN", "?") + "\\" + user
    run.add(INFO, "זהות", f"משתמש {_ltr(account)}, מחשב {_ltr(host)}, SID {_ltr(sid.value or '?')}")
    if winfile.is_elevated_admin():
        run.add(PARTIAL, "הרצה בהרשאות מנהל מערכת",
                "חשבון כזה עובר כמעט כל בדיקת הרשאות, ולכן התוצאות אינן משקפות עורך רגיל. יש להריץ שוב כמשתמש רגיל.")  # fmt: skip
    where = attempt(lambda: winfile.canonical_path(folder))
    kind, unc = ("local", folder) if where.code else where.value
    if where.code:
        run.add(PARTIAL, "נתיב", f"לא ניתן להמיר את הנתיב לצורה אחידה: {_failure(where.code)}")
    elif kind == "local":
        run.add(PARTIAL, "נתיב", f"התיקייה נמצאת בכונן מקומי של מחשב זה ולא בשרת: {_ltr(unc)}")
    else:
        mapped = f" (הכונן הממופה {_ltr(folder[:2])} הומר)" if kind == "mapped" else ""
        run.add(PASS, "נתיב", f"{_ltr(unc)}{mapped}")

    run.say("קורא את רשימת הקבצים")
    listing = attempt(lambda: _names(folder), 60)
    if listing.code:
        run.add(FAIL, "קריאה ורשימת קבצים", _failure(listing.code))
        run.add(SKIP, "בדיקות הכתיבה וההקשחה", "לא נוצר דבר: אין גישה לקריאה בתיקייה.")
        return
    names = listing.value
    run.add(PASS, "קריאה ורשימת קבצים", f"{_n(len(names), 'פריט אחד', 'פריטים')}, {_sec(listing.seconds)}")
    if kind != "local":
        _share_settings(run, unc)
    _existing_log(run, folder, names, sid.value or "")
    if run.stopped:  # the last point before anything is created; after it the suite runs on, so that it can clean up
        run.add(SKIP, "בדיקות הכתיבה וההקשחה", "לא נוצר דבר: הריצה הופסקה.")
        return
    _write_checks(run, folder, names, sid.value or "")


def _share_settings(run: Run, unc: str) -> None:
    flags = attempt(lambda: winfile.share_flags(unc))
    title = "הגדרות השיתוף (Offline Files, DFS)"
    if flags.code:
        run.add(SKIP, title, f"השרת לא סיפק את ההגדרות: {_failure(flags.code)}")
        return
    value = flags.value
    caching = {0x00: "ידני", 0x10: "אוטומטי למסמכים", 0x20: "אוטומטי לתוכניות", 0x30: "מושבת"}[value & 0x30]
    problems = []
    if value & 0x30 in (0x10, 0x20):
        problems.append("הקבצים בשיתוף נשמרים אוטומטית במטמון של המחשב (Offline Files): מומלץ להשבית עבור תיקיית הלוח")
    if value & 0x3:
        problems.append("השיתוף הוא חלק מ-DFS: אם יש כמה שרתי יעד, ראיית הקבצים עלולה להתעכב")
    detail = f"מצב מטמון {caching}; DFS: {'כן' if value & 0x3 else 'לא'}; "
    detail += f"הסתרת תיקיות לפי הרשאה: {'כן' if value & 0x800 else 'לא'}"
    run.add(PARTIAL if problems else PASS, title, ". ".join([detail, *problems]))


def _existing_log(run: Run, folder: str, names: set[str], sid: str) -> None:
    """Read-only look at the real data folder `log`, when there is one: its newest shard and a file of this user."""
    title = "קריאה בתיקיית log הקיימת"
    if "log" not in names:
        run.add(INFO, title, "אין בתיקייה תיקיית log: זו עדיין אינה תיקיית לוח.")
        return
    log = os.path.join(folder, "log")
    shards = attempt(lambda: sorted(n for n in _names(log) if re.fullmatch(r"\d{4}", n)))
    if shards.code or not shards.value:
        run.add(PARTIAL if shards.code else INFO, title, _failure(shards.code) if shards.code else "אין בה עדיין תיקיות משנה.")
        return
    newest = os.path.join(log, shards.value[-1])
    files = attempt(lambda: sorted(_names(newest)))
    if files.code:
        run.add(PARTIAL, title, _failure(files.code))
        return
    own = None
    for name in files.value[:20]:  # a look at the first few only: this is a probe, not a scan
        owner = attempt(lambda name=name: winfile.owner_of(os.path.join(newest, name)))
        if sid and not owner.code and owner.value.endswith(f"({sid})"):
            own = owner.value
            break
    mine = f"בעלים של קובץ שלך: {_ltr(own)}" if own else "בין הקבצים הראשונים אין קובץ של המשתמש הזה."
    count = _n(len(files.value), "קובץ אחד", "קבצים")
    run.add(PASS, title, f"{count} בתיקייה {_ltr(shards.value[-1])}, {_sec(files.seconds)}. {mine}")


def _no_write(run: Run, code: int, note: str = "") -> None:
    run.facts["can_create"] = False
    text = f"{_VIEWER} (קוד Win32 {code})" if winfile.classify(code) == winfile.DENIED else _failure(code, writing=True)
    run.add(FAIL, "הרשאת כתיבה (בדיקה מקדימה, בלי ליצור דבר)", f"{text} {note}".strip())
    run.add(SKIP, "יצירת קובץ, הקשחה ובעלות", "לא נוצר דבר. בחשבון צופה זו התוצאה הצפויה.")


def _write_checks(run: Run, folder: str, names: set[str], sid: str) -> None:
    root, made = os.path.join(folder, "_probe"), []  # `made`: what this run creates, removed again if the folder allows
    deepest = os.path.join(os.getcwd(), root, _folder_name(), f"probe-{_stamp()}-xxxx.shard")  # the longest folder it makes
    if len(deepest) >= MAX_PATH - 12 and not folder.startswith("\\\\?\\"):  # the extended-length form has no limit
        run.add(FAIL, "אורך הנתיב",
                f"נתיב התיקייה הארוך ביותר של הבדיקה באורך {len(deepest)} תווים. כשנתיבים ארוכים כבויים (ברירת המחדל) "
                f"Windows מסרב ליצור תיקייה מ-{MAX_PATH - 12} תווים וקובץ מ-{MAX_PATH} תווים, ומדווח 'לא נמצא' "
                "(קוד 3 או 206), ואין זו תיקייה חסרה. יש לקצר את נתיב התיקייה.")  # fmt: skip
        run.add(SKIP, "יצירת קובץ, הקשחה ובעלות", "לא נוצר דבר.")
        return
    run.say("בודק הרשאת כתיבה")
    if "_probe" not in names:  # dry run first, so that a viewer causes nothing to be created
        refused = (attempt(lambda: winfile.can_open(folder, winfile.FILE_ADD_SUBDIRECTORY, folder=True)).code
                   or attempt(lambda: os.mkdir(root)).code)  # fmt: skip
        if refused and refused not in winfile.FILE_EXISTS:  # a taken name: another run made it since the listing
            _no_write(run, refused, f"התיקייה {_ltr('_probe')} אינה קיימת, ולא ניתן ליצור אותה.")
            return
        if not refused:
            made.append(root)  # only what THIS run created is removed again
    inside = attempt(lambda: _names(root))
    dry = attempt(lambda: winfile.can_open(root, winfile.FILE_ADD_FILE, folder=True))
    if dry.code:
        _no_write(run, dry.code)
        _clean_up(run, made, root)  # the `_probe` folder this run has just made, if any
        return
    target = os.path.join(root, _folder_name())
    if _folder_name() not in (inside.value or set()):
        if attempt(lambda: os.mkdir(target)).code:  # may add files but not folders: write straight into _probe
            target = root
        else:
            made.append(target)
    run.add(PASS, "הרשאת כתיבה (בדיקה מקדימה, בלי ליצור דבר)", f"אפשר ליצור קבצים ב-{_ltr(root)}")

    stem = os.path.join(target, f"probe-{_stamp()}-{secrets.token_hex(2)}")
    path, data = stem + ".csv", _payload("s1")
    run.say("יוצר קובץ בדיקה")
    created = attempt(lambda: _create(path, data))
    run.facts["can_create"] = not created.code
    if created.code:
        run.add(FAIL, "יצירה, כתיבה, flush וסגירה", "הבדיקה המקדימה עברה אבל היצירה בפועל נכשלה: "
                + _failure(created.code, writing=True))  # fmt: skip
        run.add(SKIP, "הקשחה ובעלות", "אין קובץ לבדוק.")
        _clean_up(run, made, target)
        return
    made.append(path)
    run.add(PASS, "יצירה, כתיבה, flush וסגירה",
            f"הבדיקה המקדימה והיצירה בפועל הסכימו. נוצר קובץ של {len(data)} בתים תחת השם הסופי, {_sec(created.seconds)}")  # fmt: skip
    back, raw = attempt(lambda: _read(path)), attempt(lambda: _read(path, unbuffered=True))
    run.facts["readback"] = None if back.code else back.value == data  # None: the read failed, the bytes are unknown
    if back.code or back.value != data:
        run.add(FAIL, "קריאה חוזרת באותם בתים", _failure(back.code) if back.code else "הבתים שנקראו שונים מאלה שנכתבו.")
    elif raw.code or raw.value != data:
        run.add(PARTIAL, "קריאה חוזרת באותם בתים",
                "קריאה רגילה זהה, אבל קריאה ללא מטמון (NO_BUFFERING) " + (f"נכשלה: {_failure(raw.code)}" if raw.code else "החזירה בתים שונים"))  # fmt: skip
    else:
        run.add(PASS, "קריאה חוזרת באותם בתים", "קריאה רגילה וקריאה ללא מטמון זהות למה שנכתב")
    made.extend(_hardening(run, path, stem))
    made.extend(_torn_and_shard(run, stem, data))
    _owner(run, path, sid)
    _clean_up(run, made, target)


def _verdict(label: str, code: int) -> str:
    """One re-open outcome in words; a label that starts with a feminine noun takes the feminine 'refused' / 'allowed'."""
    feminine = label.startswith(("כתיבה", "הוספה", "מחיקה"))
    if code == 5:
        return "נדחתה" if feminine else "נדחה"
    return ("מותרת" if feminine else "מותר") if code == 0 else _failure(code)


def _hardening(run: Run, path: str, stem: str) -> list[str]:
    """Whether anybody, the creator included, may change the file after it was written: all five re-opens, the
    rename and a real delete refused (error 5) means the folder is hardened, any success means it is not, anything
    else leaves it undecided. Returns the files this left behind, for the clean-up."""
    rights = (("כתיבה לקובץ קיים", winfile.FILE_WRITE_DATA), ("הוספה לקובץ קיים", winfile.FILE_APPEND_DATA),
              ("מחיקה", winfile.DELETE), ("שינוי הרשאות", winfile.WRITE_DAC), ("שינוי בעלים", winfile.WRITE_OWNER))  # fmt: skip
    run.say("בודק אם אפשר לשנות קובץ אחרי יצירתו")
    codes = {label: attempt(lambda a=access: winfile.can_open(path, a)).code for label, access in rights}
    renamed = attempt(lambda: os.rename(path, stem + ".renamed"))
    extra = []
    if not renamed.code:
        back = attempt(lambda: os.rename(stem + ".renamed", path))  # put it back: change nothing that can be avoided
        extra = [] if not back.code else [stem + ".renamed"]
    codes["שינוי שם"] = renamed.code
    if all(code == 5 for code in codes.values()):
        # the last test is a real delete of a spare file: FILE_DELETE_CHILD on the folder allows it although the
        # re-open for DELETE was refused
        spare = stem + ".del"
        if attempt(lambda: _create(spare, _payload("s1"))).code:
            codes["מחיקה בפועל"] = winfile.NO_CODE  # no spare file: the delete could not be tried
        else:
            codes["מחיקה בפועל"] = attempt(lambda: os.remove(spare)).code
            if codes["מחיקה בפועל"]:
                extra.append(spare)  # a hardened folder: the spare file stays
    taken = attempt(lambda: winfile.FileHandle(path, winfile.GENERIC_WRITE, disposition=winfile.CREATE_NEW).close()).code
    shown = "; ".join(f"{label}: {_verdict(label, code)}" for label, code in codes.items())
    shown += f"; יצירה מחדש באותו שם: {'נדחתה' if taken in winfile.FILE_EXISTS or taken == 5 else 'לא נדחתה כמצופה'}"
    title = "הקשחת התיקייה (אי אפשר לשנות קובץ אחרי יצירתו)"
    if winfile.is_elevated_admin():
        run.facts["hardened"] = None
        run.add(SKIP, title, "לא הוכרע: הבדיקה רצה בהרשאות מנהל מערכת. " + shown)
    elif all(code == 5 for code in codes.values()):
        run.facts["hardened"] = True
        run.add(PASS, title, "לא ניתן לשנות קובץ אחרי יצירתו, גם לא על ידי יוצרו. " + shown)
    elif any(code == 0 for code in codes.values()):
        run.facts["hardened"] = False
        run.add(FAIL, title, "הלוח לא מוקשח: מי שיש לו הרשאת כתיבה יכול לשנות או למחוק קבצים של אחרים גם מחוץ לתוכנה. "
                f"אם לחשבון הזה יש Full control בתיקייה (למשל חבר בקבוצת {_ltr('Board-Admins')}, גם בלי הפעלה "
                "בהרשאות מנהל), זו התוצאה הצפויה: יש להריץ מחשבון עורך רגיל. " + shown)  # fmt: skip
    else:
        run.facts["hardened"] = None
        run.add(PARTIAL, title, "לא הוכרע (קובץ בשימוש או שגיאה אחרת). " + shown)
    return extra


def _torn_and_shard(run: Run, stem: str, data: bytes) -> list[str]:
    """A torn file squatting a name cannot be completed (so a retry uses a new name), and the folder for the next
    batch of files can be created. Returns what this made, for the clean-up."""
    made = []
    torn, retry = stem + ".att0", stem + ".att1"
    title = "קובץ חתוך ושליחה חוזרת בשם חדש"
    half = attempt(lambda: _create(torn, data[: PAYLOAD_SIZE // 2]))
    if not half.code:
        made.append(torn)
    complete = attempt(lambda: winfile.can_open(torn, winfile.FILE_APPEND_DATA)) if not half.code else half
    again = attempt(lambda: _create(retry, data)) if not half.code else half
    if not again.code:
        made.append(retry)
    if half.code or again.code:
        run.add(FAIL, title, _failure(half.code or again.code, writing=True))
    else:
        refused = {0: "אפשר להשלים קובץ חתוך (הלוח לא מוקשח).", 5: "השלמת הקובץ החתוך נדחתה, כמצופה."}
        run.add(PASS, title, "קובץ חלקי נשאר תחת שמו, והשליחה החוזרת הצליחה בשם אחר. "
                + refused.get(complete.code, "לא הוכרע אם אפשר להשלים קובץ חתוך: " + _failure(complete.code, writing=True)))  # fmt: skip
    shard = stem + ".shard"  # a new name every run: an old folder that could not be deleted must not pass for this mkdir
    folder = attempt(lambda: os.mkdir(shard))
    title = "יצירת תיקיית משנה (לאצווה הבאה של קבצים)"
    if folder.code:
        run.add(FAIL, title, _failure(folder.code, writing=True))
    else:
        made.insert(0, shard)
        run.add(PASS, title, "אפשר ליצור תיקיות משנה")
    run.facts["next_files"] = not (half.code or again.code or folder.code)  # the decision needs both rows to be good
    return made


def _owner(run: Run, path: str, sid: str) -> None:
    owner = attempt(lambda: winfile.owner_of(path))
    title = "בעלות על הקובץ שנוצר"
    if owner.code:
        run.add(SKIP, title, _failure(owner.code))
    elif sid and owner.value.endswith(f"({sid})"):
        run.add(PASS, title, f"הבעלים הוא המשתמש עצמו: {_ltr(owner.value)}")
    else:
        run.add(PARTIAL, title, f"הבעלים אינו המשתמש עצמו: {_ltr(owner.value)}. זיהוי הכותב לפי בעלות הקובץ לא יעבוד.")


def _clean_up(run: Run, made: list[str], target: str) -> None:
    """Removes what this run made when the folder allows it (newest first); on a hardened folder the files stay."""
    if not made:
        return
    left = [path for path in reversed(made) if attempt(lambda path=path: _remove(path)).code]
    if left:
        count = _n(len(left), "פריט אחד נשאר", "פריטים נשארו")
        run.add(INFO, "קבצי בדיקה שנשארו", f"{count} ב-{_ltr(target)}. המחיקה אפשרית רק בהרשאות ניהול.")
    else:
        run.add(INFO, "קבצי בדיקה", "קבצי הבדיקה נמחקו בסיום.")


# ------------------------------------------------------------------------------------------------ suite 2


def suite_scale(run: Run, scratch: str) -> None:
    """2,000 small files in a scratch folder: creation rate, listing times (first and repeated) at 500 and 2,000
    names, 200 files read with 1 and with 8 threads; then everything is deleted again."""
    run.suite = 2
    work = os.path.join(scratch, f"probe-{_folder_name()}-{_stamp()}")
    made = attempt(lambda: os.mkdir(work))
    if made.code:
        run.add(FAIL, "תיקיית הניסוי", _failure(made.code, writing=True))
        return
    paths = [os.path.join(work, f"f{i:05d}.csv") for i in range(2000)]

    def create(start: int, stop: int) -> None:
        for i in range(start, stop):
            if run.stopped:
                return
            _create(paths[i], _payload(f"s2-{i}"))
            if i % 250 == 249:
                run.say(f"נוצרו {i + 1} מתוך 2,000 קבצים")

    def listing(expected: int) -> tuple[str, str, float | None]:
        """Two listings of the folder: (status, text, seconds of the repeated one; None when one failed or was short)."""
        first, again = attempt(lambda: len(_names(work)), 300), attempt(lambda: len(_names(work)), 300)
        text = f"ראשונה {_sec(first.seconds)}, חוזרת {_sec(again.seconds)}"
        for one in (first, again):
            if one.code:
                return FAIL, f"{text}: {_failure(one.code)}", None
            if one.value != expected:
                return FAIL, f"{text}: מספר השמות שנמצאו {one.value:,}, צפוי {expected:,}", None
        return INFO, f"{text} ({expected:,} שמות)", again.seconds

    def read(sample: list[str], workers: int) -> int:
        with ThreadPoolExecutor(workers) as pool:
            return sum(size != PAYLOAD_SIZE for size in pool.map(lambda p: len(_read(p)), sample))

    run.say("יוצר 2,000 קבצים קטנים")
    part1 = attempt(lambda: create(0, 500), 900)
    status500, scan500, _ = listing(500)
    part2 = attempt(lambda: create(500, 2000), 1800) if not part1.code else part1
    status2000, scan2000, warm = listing(2000)
    if part1.code or part2.code:
        run.add(FAIL, "יצירת קבצים", _failure(part1.code or part2.code, writing=True))
    elif run.stopped:
        run.add(PARTIAL, "יצירת קבצים", "הבדיקה הופסקה לפני שנוצרו כל הקבצים.")
    else:
        total = part1.seconds + part2.seconds
        run.facts["scan2000"] = warm  # None when a listing failed or was short: the decision then says "not measured"
        run.add(INFO, "יצירת קבצים", f"2,000 קבצים של {PAYLOAD_SIZE} בתים, כל אחד עם flush: {_sec(total)} "
                f"({_n(round(2000 / total), 'קובץ אחד בשנייה', 'קבצים בשנייה')})")
        run.add(status500, "רשימת 500 שמות", scan500)
        run.add(status2000, "רשימת 2,000 שמות", scan2000)
        run.say("קורא 200 קבצים בחוט אחד ובשמונה חוטים")
        one, eight = attempt(lambda: read(paths[:200], 1), 600), attempt(lambda: read(paths[200:400], 8), 600)
        run.facts["read200_8"] = eight.seconds if not eight.code else None
        if one.code or eight.code:
            run.add(FAIL, "קריאת 200 קבצים", _failure(one.code or eight.code))
        else:
            wrong = one.value + eight.value
            run.add(INFO if not wrong else FAIL, "קריאת 200 קבצים",
                    f"חוט אחד {_sec(one.seconds)}, שמונה חוטים {_sec(eight.seconds)}" + (f"; {_n(wrong, 'קובץ אחד', 'קבצים')} בגודל לא צפוי" if wrong else ""))  # fmt: skip

    run.say("מוחק את קבצי הניסוי")
    cleaned = attempt(lambda: _delete_folder(work), 1800)
    if cleaned.code:
        run.add(PARTIAL, "ניקוי", f"קבצי הניסוי לא נמחקו עד הסוף ב-{_ltr(work)}: {_failure(cleaned.code, writing=True)}")
    else:
        run.add(INFO, "ניקוי", f"הקבצים נמחקו, {_sec(cleaned.seconds)}")


# ------------------------------------------------------------------------------------------------ suite 3

# the names suite 3 makes (session = 6 hex digits, rounds 'f' = file or 'd' = folder + two digits): a leftover sweep
# and the answering PC touch exactly these and nothing else that may be lying in the folder
_PING_NAME = re.compile(r"(?:(?:go|ready|done|bye)-[0-9a-f]{6}|[ab]-[0-9a-f]{6}-[fd]\d{2})")


def _wait_for(run: Run, folder: str, name: str, limit: float) -> float | None:
    """Looks at the listing every 0.2 s until `name` is there; its seconds, or None at the limit or on cancel.
    A listing is what the real program will poll with, so its caches are what this measures."""
    start = time.perf_counter()
    while not run.stopped and time.perf_counter() - start < limit:
        if name in (_look(folder) or ()):  # a failed look: the network blinked, the next one decides
            return time.perf_counter() - start
        run.cancel.wait(POLL)
    return None


def _make(path: str, letter: str, tag: str) -> None:
    """The thing a ping-pong message is: a new folder ('d') or a new small file ('f')."""
    os.mkdir(path) if letter == "d" else _create(path, _payload(tag))


def _forget(shared: str, session: str) -> None:
    """Removes this session's files, and the folder when nothing else is left in it. The other PC may still be
    closing its last file (a sharing violation), so the pass is repeated a few times, a moment apart."""
    for _ in range(5):
        busy = False
        for name in sorted(_look(shared) or (), key=lambda n: not n.startswith("go-")):  # go- first: no live-looking leftover
            if _PING_NAME.fullmatch(name) and session in name:  # never a file that only contains the session
                code = attempt(lambda name=name: _remove(os.path.join(shared, name))).code
                busy = busy or winfile.classify(code) == winfile.IN_USE
        if not busy:
            break
        time.sleep(POLL)
    attempt(lambda: os.rmdir(shared))  # only when nothing is left in it


def suite_pingpong(run: Run, scratch: str, role: str) -> None:
    """Two PCs on one scratch folder, no clocks compared: PC 1 makes a file and waits to see PC 2's answer file,
    PC 2 answers every file it sees. Half of PC 1's round trip is the one-way visibility delay (poll step 0.2 s).
    One pair of PCs per scratch folder: the sweep of leftovers at the start removes any session file of this suite."""
    run.suite = 3
    shared = os.path.join(scratch, "pingpong")
    made = attempt(lambda: os.makedirs(shared, exist_ok=True))
    if made.code:
        run.add(FAIL, "תיקיית ההתכתבות", _failure(made.code, writing=True))
        return
    (_ping_start if role == "start" else _ping_answer)(run, shared)


def _ping_start(run: Run, shared: str, rounds: int = 20) -> None:
    session = secrets.token_hex(3)
    for name in _look(shared) or ():  # leftovers of an earlier run: only names this suite makes
        if _PING_NAME.fullmatch(name):
            attempt(lambda name=name: _remove(os.path.join(shared, name)))
    go = attempt(lambda: _create(os.path.join(shared, f"go-{session}"), _payload("go")))
    if go.code:
        run.add(FAIL, "המחשב המתחיל לא הצליח לכתוב", _failure(go.code, writing=True))
        _forget(shared, session)  # a timed-out create may still land late
        return
    run.say("ממתין שהמחשב השני יתחיל לענות (יש להפעיל בו את אותה בדיקה בתפקיד 'עונה')")
    if _wait_for(run, shared, f"ready-{session}", 600) is None:
        if not run.stopped:
            run.add(FAIL, "המחשב השני לא ענה", "תוך 10 דקות לא הופיע קובץ תשובה. יש להפעיל במחשב השני את אותה בדיקה בתפקיד 'עונה', באותה תיקיית ניסוי.")  # fmt: skip
        _forget(shared, session)  # else the answering PC would take this dead start file for a session
        return
    delays: dict[str, list[float]] = {"קובץ חדש": [], "תיקייה חדשה": []}
    lost: list[str] = []
    for label, letter in (("קובץ חדש", "f"), ("תיקייה חדשה", "d")):
        for n in range(1, rounds + 1):
            if run.stopped:
                break
            run.say(f"{label}: סבב {n} מתוך {rounds}")
            ours, theirs = os.path.join(shared, f"a-{session}-{letter}{n:02d}"), f"b-{session}-{letter}{n:02d}"
            start = time.perf_counter()
            made = attempt(lambda ours=ours, letter=letter: _make(ours, letter, "ping"))
            seen = _wait_for(run, shared, theirs, 120) if not made.code else None
            if seen is None:
                if made.code:  # our own write failed: the other PC was never asked
                    run.add(FAIL, f"המחשב המתחיל לא הצליח לכתוב ({label})", _failure(made.code, writing=True))
                elif not run.stopped:  # a stop is not a lost round
                    lost.append(label)
                break  # no answer, or our own write failed: later rounds would only repeat that
            delays[label].append((time.perf_counter() - start) / 2)
    if not run.stopped:  # after a stop the file would be removed at once, so the other PC would never see it
        finished = attempt(lambda: _create(os.path.join(shared, f"done-{session}"), _payload("done")))
        if finished.code:
            run.add(FAIL, "המחשב המתחיל לא הצליח לכתוב (סיום הבדיקה)",
                    "יש לעצור את המחשב העונה ידנית. " + _failure(finished.code, writing=True))
        else:
            _wait_for(run, shared, f"bye-{session}", 30)
    _forget(shared, session)
    for label, values in delays.items():
        if values:
            run.add(INFO, f"נראות ({label})",
                    f"{_n(len(values), 'סבב אחד', 'סבבים')}. חציון {_sec(_percentile(values, 0.5))}, אחוזון 95: {_sec(_percentile(values, 0.95))}, "
                    f"מקסימום {_sec(max(values))} (חצי זמן הלוך-ושוב, דיוק כ-{POLL} שניות)")  # fmt: skip
    all_values = [v for values in delays.values() for v in values]
    if len(all_values) == 2 * rounds:  # a stopped run or a lost round gives no p95: too few samples to decide on
        run.facts["p95"] = _percentile(all_values, 0.95)
    run.facts["lost_rounds"] = len(lost)
    if lost:
        run.add(FAIL, "סבב בלי תשובה", f"במחשב השני לא נראתה תשובה תוך שתי דקות: {', '.join(lost)}.")
    run.add(SKIP, "קריאה חוזרת שאינה מהמטמון המקומי",
            "לא נבדק אוטומטית: יש לנתק את הרשת במחשב הראשון מיד אחרי שכתב קובץ וקרא אותו, ולבדוק שהמחשב השני רואה את הקובץ.")  # fmt: skip


def _ping_answer(run: Run, shared: str) -> None:
    """Answers every message of the start file it sees. When its start file is gone and another one is there (the
    starter ran again) it follows the new session; no start file at all means the starter is gone or just about to
    begin again, so it keeps looking."""
    run.say("ממתין להתחלה מהמחשב הראשון (יש להפעיל בו את אותה בדיקה בתפקיד 'מתחיל')")
    session, answered, failed, done = None, set(), [], False
    start = time.perf_counter()
    while not (run.stopped or done) and time.perf_counter() - start < (3600 if session else 1800):
        names = _look(shared)
        if names is None:  # the network blinked: the next look decides
            run.cancel.wait(POLL)
            continue
        done = session is not None and f"done-{session}" in names
        starts = sorted(n[3:] for n in names if n.startswith("go-") and _PING_NAME.fullmatch(n)
                        and f"done-{n[3:]}" not in names)  # a session that is already finished is no start
        if starts and not done and (session is None or f"go-{session}" not in names):  # a first or a new start
            session, answered, failed = starts[0], set(), []
            ready = attempt(lambda session=session: _create(os.path.join(shared, f"ready-{session}"), _payload("ready")))
            if ready.code and ready.code not in winfile.FILE_EXISTS:  # taken: this PC is already in this session
                run.add(FAIL, "המחשב העונה לא הצליח לכתוב", _failure(ready.code, writing=True))
                return
        for name in sorted(names):
            if session is not None and name.startswith(f"a-{session}-") and name not in answered:
                reply, letter = os.path.join(shared, "b" + name[1:]), name.rsplit("-", 1)[1][0]
                answered.add(name)  # one try per message: a second try could meet the late result of the first
                sent = attempt(lambda reply=reply, letter=letter: _make(reply, letter, "pong"))
                if sent.code and sent.code not in winfile.FILE_EXISTS:  # taken: an earlier run of this PC answered it
                    failed.append(sent.code)
                run.say(f"ענה על {_n(len(answered) - len(failed), 'הודעה אחת', 'הודעות')}. אם המחשב הראשון נעצר, יש לעצור גם כאן")
        run.cancel.wait(POLL)
    if session is None:
        if not run.stopped:
            run.add(FAIL, "לא התחילה בדיקה במחשב הראשון", "תוך 30 דקות לא הופיע קובץ התחלה בתיקיית הניסוי.")
        return
    if done:
        attempt(lambda: _create(os.path.join(shared, f"bye-{session}"), _payload("bye")))
    if failed:
        run.add(FAIL, "המחשב עונה", f"תשובות שלא נכתבו: {len(failed)} מתוך {len(answered)}. {_failure(failed[0], writing=True)}")
    else:
        count = _n(len(answered), "הודעה אחת", "הודעות")
        run.add(PASS if done and answered else PARTIAL, "המחשב עונה", f"ענה על {count}. את מספרי הנראות מציג הדוח של המחשב המתחיל.")


# ------------------------------------------------------------------------------------------------ suite 4


def suite_writeloop(run: Run, scratch: str, seconds: int, recheck: tuple[int, ...] = (60,)) -> None:
    """One small flushed file per second for `seconds` seconds (pull the network cable meanwhile). Every failure
    is logged with its Win32 code and how long the call blocked; afterwards the folder shows which files really
    landed, and again after each `recheck` delay (does a stalled write ever complete late?). The result is PASS
    only when the drill really happened (a write failed with a network error, or blocked for STALL seconds) and the
    loop ran to its end."""
    run.suite = 4
    work = os.path.join(scratch, f"writeloop-{_folder_name()}-{_stamp()}")
    made = attempt(lambda: os.mkdir(work))
    if made.code:
        run.add(FAIL, "תיקיית הניסוי", _failure(made.code, writing=True))
        return
    log: list[tuple[int, str, int, float]] = []  # (second, name, code, seconds blocked)
    expected: dict[str, int] = {}
    begin = time.perf_counter()
    late = 0.0  # seconds that calls took beyond their tick: they push the end of the loop back
    for i in range(seconds):
        if run.stopped or i * TICK + late >= seconds:  # blocked calls use up the time as well as the ticks
            break
        tick, name, data = time.perf_counter(), f"w{i:05d}.csv", _payload(f"s4-{i}")
        expected[name] = len(data)
        out = attempt(lambda name=name, data=data: _create(os.path.join(work, name), data), 75)
        late += max(0.0, out.seconds - TICK)
        log.append((round(tick - begin), name, out.code, out.seconds))
        run.say(f"קובץ {i + 1} מתוך {seconds}" + (f": נכשל, {_failure(out.code, writing=True)}" if out.code else ""))
        run.cancel.wait(max(0.0, TICK - (time.perf_counter() - tick)))
    interrupted = run.stopped
    if not interrupted and len(log) < seconds:
        run.add(INFO, "הלולאה קוצרה", f"ניסיונות שבוצעו: {len(log)} מתוך {seconds}. קריאות שנחסמו אצל שרת שאינו מגיב "
                f"האריכו את הזמן, והלולאה נעצרה בתום {seconds} שניות.")

    def landed() -> dict[str, int] | None:
        for _ in range(36):  # the network may still be down: look again for up to three minutes
            found = attempt(lambda: {e.name: e.stat().st_size for e in os.scandir(work)}, 60)
            if not found.code:
                return found.value
            run.say("ממתין לחיבור כדי לבדוק אילו קבצים נכתבו")
            if run.cancel.wait(5):
                break
        return None

    after = landed()
    if after is None:
        why = "הריצה הופסקה לפני שהשרת ענה" if run.stopped else "השרת לא היה זמין לבדיקה אחרי הלולאה"
        run.add(PARTIAL if run.stopped else FAIL, "בדיקת הקבצים שנכתבו",
                f"{why}. קבצי הניסוי לא נמחקו ונשארו ב-{_ltr(work)}.")
        return
    failed = [row for row in log if row[2]]
    lost = [name for _, name, code, _ in log if not code and after.get(name) != expected[name]]
    extra = [name for _, name, code, _ in log if code and after.get(name) == expected[name]]
    torn = [name for name, size in after.items() if name in expected and size != expected[name]]
    # the cable-pull case was exercised only if the loop ran to its end, something was confirmed and the network
    # visibly stopped: a write failed with a network error, or one blocked for STALL seconds
    longest = max((row[3] for row in log), default=0.0)
    disturbed = any(winfile.classify(row[2]) in NETWORK_DOWN for row in failed) or longest >= STALL
    drilled = disturbed and not interrupted and len(failed) < len(log)
    if lost or drilled:
        run.facts["lost_confirmed"] = len(lost)
    status = FAIL if lost else PASS if drilled else PARTIAL
    if lost:
        found = _n(len(lost), "קובץ אחד אושר ואינו בתיקייה", "קבצים אושרו ואינם בתיקייה")
        found += f" (אובדן של כתיבה מאושרת): {', '.join(lost[:10])}"
    elif log and len(failed) == len(log):
        found = "אף כתיבה לא אושרה, ולכן לא נבדק אם כתיבה שאושרה אובדת."
    else:
        found = "כל קובץ שאושר נמצא בתיקייה."
        if not drilled:
            found += " התנהגות בניתוק לא נבדקה: לא נצפה ניתוק או עיכוב, או שהבדיקה הופסקה."
    run.add(status, "קבצים שאושרו וגם נמצאו בתיקייה",
            f"ניסיונות: {len(log)}, אושרו: {len(log) - len(failed)}, נכשלו: {len(failed)}, "
            f"החסימה הארוכה ביותר: {_sec(longest)}. {found}")
    if failed:
        run.add(INFO, "כשלים בכתיבה", f"נכתבו אף שדווח ככישלון (צפוי): {len(extra)}; קבצים חתוכים: {len(torn)}.")
        for second, name, code, blocked in failed:
            run.add(INFO, f"שנייה {second}, {_ltr(name)}", f"{_failure(code, writing=True)}; חסם {_sec(blocked)}; "
                    + ("הקובץ נכתב בפועל" if name in extra else "הקובץ לא נכתב"))  # fmt: skip
    waited = 0
    for delay in sorted(recheck):  # ascending: each delay is counted from the end of the loop
        if run.cancel.wait(max(0, delay - waited)):
            break
        waited = delay
        later = landed()
        changed = [n for n in expected if later is not None and later.get(n) != after.get(n)]
        result = _n(len(changed), "קובץ אחד השתנה", "קבצים השתנו") + " מאז הבדיקה הראשונה"
        result += " (כתיבה שהסתיימה באיחור)" if changed else ""
        run.add(INFO, f"בדיקה חוזרת אחרי {delay} שניות", "לא ניתן היה לבדוק" if later is None else result)
        after = later or after

    if attempt(lambda: _delete_folder(work), 300).code:
        run.add(PARTIAL, "ניקוי", f"קבצי הניסוי לא נמחקו עד הסוף ב-{_ltr(work)}")


# ------------------------------------------------------------------------------------------------ decision and report


def _decide(run: Run, suites: tuple[int, ...]) -> None:
    """The go / no-go matrix from the numbers the suites left; the limits are PROPOSALS for IT to confirm."""
    run.suite = 0
    facts = run.facts
    if facts.get("scratch_local") and set(suites) & {2, 3, 4}:
        run.add(PARTIAL, "תיקיית הניסוי בכונן מקומי", "התיקייה בכונן מקומי של מחשב זה ולא בשרת: המספרים שלהלן אינם מודדים שרת.")
    if 1 in suites:
        create, back, hardened = facts.get("can_create"), facts.get("readback"), facts.get("hardened")
        title = "מבנה ההרשאות של הלוח"
        if create is None:
            run.add(SKIP, title, "בדיקה 1 לא הורצה או שלא הגיעה לשלב הכתיבה.")
        elif not create:
            run.add(FAIL, title, "לא ניתן ליצור קובץ בחשבון הזה. בחשבון עורך: לעצור ולתכנן מחדש. בחשבון צופה: זו התוצאה הצפויה.")
        elif back is False:
            run.add(FAIL, title, "עצרו: הקובץ שנקרא אינו זהה לזה שנכתב, ולכן אי אפשר לסמוך על אישור שמירה.")
        elif back is None:
            run.add(PARTIAL, title, "לא הוכרע: הקריאה החוזרת של הקובץ שנכתב נכשלה (ראו למעלה), ולכן לא ידוע אם אפשר לסמוך על אישור שמירה. יש להריץ שוב.")  # fmt: skip
        elif facts.get("next_files") is False:
            run.add(PARTIAL, title, "לא הוכרע: יצירת תיקיית משנה או שליחה חוזרת בשם חדש נכשלה (ראו בבדיקה 1), ולכן לא ידוע אם "
                    "הלוח יוכל לעבור לאצווה הבאה של קבצים או לשלוח שוב קובץ חתוך. יש לתקן את ההרשאות ולהריץ שוב.")  # fmt: skip
        elif hardened:
            run.add(PASS, title, f"מתאים. מבנה A (נבדק בתיקיית {_ltr('_probe')} ובחשבון זה בלבד): עורכים יכולים רק להוסיף קבצים חדשים, ולא לשנות או למחוק קיימים.")  # fmt: skip
        elif hardened is False:
            run.add(PARTIAL, title, "מתאים רק עם הסימון 'הלוח לא מוקשח' (מבנה C): הכול עובד, אבל כל עורך יכול לשנות קבצים של אחרים מחוץ לתוכנה.")  # fmt: skip
        else:
            run.add(PARTIAL, title, "הכתיבה עובדת, אבל ההקשחה לא הוכרעה: יש להריץ כמשתמש רגיל, ובלי תוכנה שמחזיקה את הקובץ.")
    limits = ((2, "scan2000", LIMIT_SCAN, "רשימה חוזרת של 2,000 שמות"),
              (2, "read200_8", LIMIT_READ, "קריאת 200 קבצים בשמונה חוטים"),
              (3, "p95", LIMIT_VISIBLE, "נראות בין מחשבים (אחוזון 95, בכיוון אחד)"))  # fmt: skip
    for suite, key, limit, label in limits:
        value = facts.get(key)
        if suite in suites and value is None:
            run.add(SKIP, label, f"לא נמדד (בדיקה {suite} לא הושלמה).")
        elif value is not None:
            run.add(PASS if value <= limit else FAIL, label, f"{_sec(value)}; הסף המוצע: {_sec(limit)}")
    if facts.get("lost_rounds"):
        run.add(FAIL, "סבבים בלי תשובה (בדיקה 3)",
                "מעל שתי דקות הלוך-ושוב, או שהמחשב השני הפסיק לענות. האחוזון למעלה אינו נמדד כשיש סבב שלא נענה.")  # fmt: skip
    lost = facts.get("lost_confirmed")
    if lost is not None:
        run.add(PASS if lost == 0 else FAIL, "כתיבה שאושרה ואבדה (בדיקה 4)", _n(lost, "קובץ אחד", "קבצים"))
    elif 4 in suites:
        run.add(SKIP, "כתיבה שאושרה ואבדה (בדיקה 4)", "לא נמדד (בדיקה 4 לא הושלמה, אף כתיבה לא אושרה, או שלא נצפה בה ניתוק או עיכוב).")
    if any(facts.get(key) is not None for _, key, *_ in limits):
        run.add(INFO, "הערה", "הספים הם הצעה בלבד, והם נתונים לאישור ה-IT.")


_HARDENING_SCOPE = (  # in a report only when the hardening check ran: what it did not look at
    f"ההקשחה נבדקה רק בתיקיית {_ltr('_probe')}, ובתיקיית log נעשתה קריאה בלבד: אם ההרשאות ב-log שונות מאלה של "
    f"{_ltr('_probe')} הדוח לא יראה זאת. חשבון עם Full control בתיקייה (למשל חבר בקבוצת {_ltr('Board-Admins')}, "
    "גם בלי הפעלה בהרשאות מנהל) יקבל 'הלוח לא מוקשח' גם בפריסה נכונה."
)
_NOT_TESTED = (
    "חשבון עורך שני, חשבון צופה וחשבון בלי גישה: הבדיקה רצה בחשבון אחד. כדי לבדוק חשבון אחר יש להריץ אותה שוב בו.",
    "השפעת אנטי-וירוס, עומס של כמה עורכים בו-זמנית, ועמידות הכתיבה אחרי קריסה או הפסקת חשמל בשרת.",
)


def build_report(run: Run, folder: str, scratch: str, suites: tuple[int, ...], ran: tuple[int, ...],
                 started: datetime) -> str:
    """The Hebrew report text. `suites` are the chosen suites, `ran` the ones that really started (fewer after a stop)."""
    host, user = _host_user()
    counts = Counter(check.status for check in run.checks)
    lines = [
        f"דוח בדיקת תיקייה משותפת - {APP_NAME} {VERSION}",
        f"נוצר: {started:%Y-%m-%d %H:%M:%S} (שעון המחשב הזה)",
        f"מחשב: {_ltr(host)}   משתמש: {_ltr(user)}",
    ]
    if 1 in suites:
        lines.append(f"תיקיית הלוח: {_ltr(folder)}")
    if scratch and set(suites) & {2, 3, 4}:
        lines.append(f"תיקיית ניסוי: {_ltr(scratch)}")
    lines += [
        "בדיקות שהורצו: " + (", ".join(f"{n} ({SUITE_NAMES[n]})" for n in ran) or "אף אחת"),
        f"סיכום: עברו {counts[PASS]}, נכשלו {counts[FAIL]}, נבדקו חלקית {counts[PARTIAL]}, לא נבדקו {counts[SKIP]}",
    ]
    if run.stopped:
        lines.append("הריצה הופסקה ידנית לפני סופה: הדוח כולל רק את מה שנעשה עד העצירה, ושורות 'עבר' מבוססות רק על החלק שהורץ.")
    for number in (0, *suites):
        rows = [check for check in run.checks if check.suite == number]
        if rows:
            lines += ["", "== החלטה (לפי ספים מוצעים) ==" if number == 0 else f"== בדיקה {number}: {SUITE_NAMES[number]} =="]
            for check in rows:
                lines.append(f"{check.status} - {check.title}")
                if check.detail:
                    lines.append(f"    {check.detail}")
    notes = [f"בדיקה {n} ({SUITE_NAMES[n]}): לא הורצה." for n in SUITE_NAMES if n not in suites]
    notes += [f"בדיקה {n} ({SUITE_NAMES[n]}): נבחרה אך לא התחילה, כי הריצה הופסקה." for n in suites if n not in ran]
    notes += [_HARDENING_SCOPE] if "hardened" in run.facts else []  # a viewer, or a stop, never gets that far
    lines += ["", "== מה לא נבדק ==", *(f"- {text}" for text in [*notes, *_NOT_TESTED])]
    return "\n".join(lines) + "\n"


def _check_arguments(folder: str, scratch: str, suites: tuple[int, ...]) -> None:
    if not suites or (1 in suites and not folder) or (set(suites) & {2, 3, 4} and not scratch) or not set(suites) <= set(SUITE_NAMES):
        raise ValueError("לא נבחרה בדיקה, או שנבחרה בדיקה בלי התיקייה שלה, או שמספר הבדיקה אינו מוכר (1 עד 4)")


def _execute(folder: str, scratch: str, suites: tuple[int, ...], role: str, seconds: int, recheck: tuple[int, ...],
             progress: Callable[[str], None] | None, cancel: threading.Event | None) -> tuple[Run, str]:
    _check_arguments(folder, scratch, suites)
    state, started = Run(progress, cancel), datetime.now()
    chosen, ran = tuple(sorted(set(suites))), []
    if set(chosen) & {2, 3, 4}:  # a scratch folder on a local drive measures this PC, not a server
        where = attempt(lambda: winfile.canonical_path(scratch))
        state.facts["scratch_local"] = not where.code and where.value[0] == "local"
    for number in chosen:
        if state.stopped:
            break
        ran.append(number)
        try:
            if number == 1:
                suite_folder(state, folder)
            elif number == 2:
                suite_scale(state, scratch)
            elif number == 3:
                suite_pingpong(state, scratch, role)
            else:
                suite_writeloop(state, scratch, seconds, recheck)
        except Exception as error:  # a mistake in one suite must not lose the report of the others
            state.add(FAIL, "שגיאה פנימית בבדיקה", repr(error))
    _decide(state, tuple(n for n in chosen if not (n == 3 and role == "answer")))  # the answering PC measures nothing
    return state, build_report(state, folder, scratch, chosen, tuple(ran), started)


def run(
    folder: str,
    scratch: str = "",
    suites: tuple[int, ...] = (1,),
    *,
    role: str = "start",
    seconds: int = 120,
    recheck: tuple[int, ...] = (60,),
    progress: Callable[[str], None] | None = None,
    cancel: threading.Event | None = None,
) -> str:
    """Runs the chosen suites (1 on `folder`; 2, 3 and 4 on `scratch`) and returns the whole Hebrew report text.

    Worker thread only: it never touches Qt objects or the sqlite connection. `progress(text)` is called from that
    thread with one short Hebrew status line per step; `cancel` (a threading.Event) stops between steps and the
    report so far is returned, with a line that says the run was stopped and which suites never started. Nothing
    it reads or writes is data of a workspace.
    """
    return _execute(folder, scratch, suites, role, seconds, recheck, progress, cancel)[1]


# ------------------------------------------------------------------------------------------------ command line

_USAGE = ("שימוש: Manager-ist.exe --probe תיקייה [--scratch תיקייה] [--suites 1,2,3,4] [--role start|answer] "
          "[--seconds N] [--recheck 60,600] [--out קובץ]")  # fmt: skip


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        """A usage error in Hebrew with the usage line and exit code 2 (argparse's own English text, when it is
        the one complaining, is only a detail after the Hebrew sentence)."""
        self.exit(2, f"שגיאה בשורת הפקודה: {message}\n{_USAGE}\n")


def _numbers(text: str, option: str) -> tuple[int, ...]:
    try:
        return tuple(int(n) for n in text.split(",") if n)
    except ValueError:
        raise ValueError(f"הערך של {option} חייב להיות רשימת מספרים מופרדים בפסיקים") from None


def run_cli(args: list[str]) -> int:
    """`Manager-ist.exe --probe FOLDER [--scratch FOLDER] [--suites 1,2,3,4] [--role start|answer] [--seconds N]
    [--recheck 60,600] [--out FILE]`. Prints the report (when there is a console) and writes it to FILE (UTF-8); a
    console-less run (the exe has no console) without --out saves it as %LOCALAPPDATA%\\Manager-ist\\probe-report-
    <stamp>.txt. FILE is checked before the run starts. Ctrl+C asks the run to stop like the dialog's stop button (it acts after
    the current long step; then the clean-up and the report). Exit code 0 when no check failed, 1 when one did, 2 for a usage error, 3 when the report could
    not be written to FILE (nothing is printed in a console-less run: use `start /wait` and read %ERRORLEVEL%)."""
    for stream in (sys.stdout, sys.stderr):  # a console or a pipe may default to a code page without Hebrew
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    parser = _Parser(prog="Manager-ist.exe --probe", add_help=False)
    parser.add_argument("--probe", required=True, metavar="FOLDER")
    parser.add_argument("--scratch", default="")
    parser.add_argument("--suites", default="1")
    parser.add_argument("--role", choices=ROLES, default="start")
    parser.add_argument("--seconds", type=int, default=120)
    parser.add_argument("--recheck", default="60")
    parser.add_argument("--out", default="")
    options = parser.parse_args(args)
    try:
        suites, recheck = _numbers(options.suites, "--suites"), _numbers(options.recheck, "--recheck")
        _check_arguments(options.probe, options.scratch, suites)
    except ValueError as error:
        parser.error(str(error))
    if options.seconds < 1:
        parser.error("הערך של --seconds חייב להיות 1 או יותר")
    out = options.out
    if not out and sys.stdout is None:  # a windowed run: the report would be lost
        from manager_ist.workspace import app_data_dir

        out = str(app_data_dir() / f"probe-report-{_stamp()}.txt")
        os.makedirs(os.path.dirname(out), exist_ok=True)
    if out:
        try:  # before the run: a mistyped path must not cost a run of minutes
            open(out, "a", encoding="utf-8").close()
        except OSError as error:
            parser.error(f"לא ניתן לכתוב את קובץ הפלט: {error}")
    progress = (lambda text: print(text, file=sys.stderr, flush=True)) if sys.stderr else None
    cancel = threading.Event()
    previous = signal.signal(signal.SIGINT, lambda *_: cancel.set())  # Ctrl+C is the dialog's stop: clean up, then report
    try:
        state, report = _execute(options.probe, options.scratch, suites, options.role, options.seconds, recheck,
                                 progress, cancel)
    finally:
        signal.signal(signal.SIGINT, previous)
    if sys.stdout is not None:  # before the file: a late failure to write it cannot cost the report
        sys.stdout.write(report)
    if out:
        try:
            with open(out, "w", encoding="utf-8-sig", newline="\r\n") as file:
                file.write(report)
        except OSError as error:
            print(f"לא ניתן לכתוב את קובץ הפלט: {error}", file=sys.stderr)
            return 3
    return 1 if any(check.status == FAIL for check in state.checks) else 0
