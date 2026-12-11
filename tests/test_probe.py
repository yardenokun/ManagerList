"""The shared-folder probe: the four suites, the decision matrix, the Hebrew report and the command line.

Real folders and real Win32 calls on local NTFS (a viewer is an explicit deny entry that the fixture removes again),
plus fault injection where a real server would be needed. Nothing here proves how a real file server behaves.
"""

import io
import itertools
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import types
from datetime import datetime

import pytest

from manager_ist import probe, winfile
from manager_ist.probe import FAIL, INFO, PARTIAL, PASS, SKIP

HOST_USER = probe._folder_name()


def report_of(folder="", scratch="", suites=(1,), **kwargs) -> str:
    return probe.run(str(folder), str(scratch), suites, **kwargs)


def has(report: str, status: str, title: str) -> bool:
    return any(line.startswith(f"{status} - {title}") for line in report.splitlines())


def detail_of(report: str, title: str) -> str:
    lines = report.splitlines()
    index = next(i for i, line in enumerate(lines) if f" - {title}" in line)
    return lines[index + 1].strip()


def denied(code: int = 5) -> OSError:
    return OSError(13, "denied", None, code)


@pytest.fixture
def board(tmp_path):
    folder = tmp_path / "board"
    folder.mkdir()
    return folder


@pytest.fixture
def scratch(tmp_path):
    folder = tmp_path / "scratch"
    folder.mkdir()
    return folder


@pytest.fixture
def deny_create(tmp_path):
    """Takes the right to create files and folders (or the `rights` given: WD files, AD folders) in a directory away
    from everybody (what a viewer has); the entry is removed again at the end, because the owner may always change
    the permissions."""
    changed = []

    def deny(path, rights="WD,AD") -> None:
        subprocess.run(["icacls", str(path), "/deny", f"*S-1-1-0:({rights})"], check=True, capture_output=True)
        changed.append(path)

    yield deny
    for path in changed:
        subprocess.run(["icacls", str(path), "/remove:d", "*S-1-1-0"], check=True, capture_output=True)


@pytest.fixture(autouse=True)
def quick_polls(monkeypatch):
    monkeypatch.setattr(probe, "POLL", 0.01)
    monkeypatch.setattr(probe, "TICK", 0.01)


@pytest.fixture(autouse=True)
def ordinary_token(monkeypatch):
    """The suite-1 tests expect the verdicts of an ordinary account: an elevated terminal must not change them."""
    monkeypatch.setattr(winfile, "is_elevated_admin", lambda: False)


@pytest.fixture(autouse=True)
def crashed_suites(monkeypatch):
    """`_execute` turns a crash inside a suite into a FAIL row and carries on, so no test would notice it: the details
    of those rows are collected here and fail the test at its end. A test that expects one empties the list itself."""
    seen: list[str] = []
    add = probe.Run.add

    def noting(self, status, title, detail=""):
        if title == "שגיאה פנימית בבדיקה":
            seen.append(detail)
        add(self, status, title, detail)

    monkeypatch.setattr(probe.Run, "add", noting)
    yield seen
    assert not seen, f"a suite crashed: {seen}"


@pytest.fixture
def plain_files(monkeypatch):
    """Makes the files of a suite with plain writes (no flush to the server): for the tests that are not about the
    create step itself, so that 2,000 files do not take half a minute."""

    def create(path, data):
        with open(path, "wb") as file:
            file.write(data)

    monkeypatch.setattr(probe, "_create", create)


# ------------------------------------------------------------------------------------------------ arguments


@pytest.mark.parametrize(
    ("args", "kwargs"),
    [(("", "", (1,)), {}), (("x", "", (2,)), {}), (("x", "", (3,)), {}), (("x", "", (4,)), {}), (("x", "s", (5,)), {}),
     (("x", "s", ()), {})],
)
def test_a_suite_without_its_folder_or_an_unknown_suite_is_refused(args, kwargs):
    stopped = threading.Event()
    stopped.set()  # if the refusal is ever lost the run stops before any suite starts, and writes nothing here
    with pytest.raises(ValueError):
        probe.run(*args, cancel=stopped, **kwargs)


def test_nothing_is_remembered_and_no_data_of_a_workspace_is_involved(board, app_data):
    report_of(board)
    assert list(app_data.iterdir()) == []  # no recents, no settings


# ------------------------------------------------------------------------------------------------ suite 1


def test_suite_1_on_an_ordinary_folder_runs_every_step_and_leaves_nothing_behind(board):
    lines: list[str] = []
    report = report_of(board, progress=lines.append)
    for title in ("קריאה ורשימת קבצים", "הרשאת כתיבה (בדיקה מקדימה, בלי ליצור דבר)", "יצירה, כתיבה, flush וסגירה",
                  "קריאה חוזרת באותם בתים", "קובץ חתוך ושליחה חוזרת בשם חדש", "יצירת תיקיית משנה (לאצווה הבאה של קבצים)",
                  "בעלות על הקובץ שנוצר"):  # fmt: skip
        assert has(report, PASS, title), title
    assert has(report, FAIL, "הקשחת התיקייה") and "הלוח לא מוקשח" in report  # an ordinary folder is layout C
    assert has(report, PARTIAL, "מבנה ההרשאות של הלוח") and "'הלוח לא מוקשח'" in report
    assert has(report, PARTIAL, "נתיב") and "כונן מקומי" in report  # a local folder is not a server
    assert "אפשר להשלים קובץ חתוך (הלוח לא מוקשח)" in report and "נדחתה, כמצופה" not in report
    assert list(board.iterdir()) == []  # the probe removed what it made, including its own _probe folder
    assert "בודק הרשאת כתיבה" in lines and all(any("א" <= c <= "ת" for c in line) for line in lines)
    assert f"⁦{board}⁩" in report  # the path keeps its order inside the Hebrew line


def test_folders_that_were_there_before_are_kept_and_only_the_files_go(board):
    own = board / "_probe" / HOST_USER
    own.mkdir(parents=True)
    report_of(board)
    assert own.is_dir() and list(own.iterdir()) == []


def test_a_viewer_is_told_so_and_nothing_is_created(board, deny_create):
    (board / "_probe").mkdir()
    deny_create(board / "_probe")
    report = report_of(board)
    assert has(report, FAIL, "הרשאת כתיבה (בדיקה מקדימה, בלי ליצור דבר)")
    assert "אין לך הרשאת כתיבה" in report and "קוד Win32 5" in report
    assert has(report, SKIP, "יצירת קובץ, הקשחה ובעלות") and "לא נוצר דבר" in report
    assert has(report, FAIL, "מבנה ההרשאות של הלוח") and "בחשבון צופה" in report
    assert list((board / "_probe").iterdir()) == []


@pytest.mark.parametrize("code", [53, 1231, 112, 2])
def test_a_refused_dry_run_for_another_reason_is_not_called_a_view_only_account(board, monkeypatch, code):
    (board / "_probe").mkdir()
    real = winfile.can_open

    def refuse(path, access, *, folder=False):
        if folder and access == winfile.FILE_ADD_FILE:
            raise OSError(0, "network", None, code)
        return real(path, access, folder=folder)

    monkeypatch.setattr(winfile, "can_open", refuse)
    report = report_of(board)
    assert has(report, FAIL, "הרשאת כתיבה (בדיקה מקדימה, בלי ליצור דבר)")
    assert "אפשר רק לצפות" not in report and probe._failure(code, writing=True) in report  # the cause, with its code


def test_without_a_probe_folder_and_without_the_right_to_make_one_nothing_is_created(board, deny_create):
    deny_create(board)
    report = report_of(board)
    assert has(report, FAIL, "הרשאת כתיבה (בדיקה מקדימה, בלי ליצור דבר)") and f"{probe._ltr('_probe')} אינה קיימת" in report
    assert list(board.iterdir()) == []


def test_a_probe_folder_made_by_this_run_is_removed_when_the_dry_run_then_refuses(board, monkeypatch):
    real = winfile.can_open

    def refuse_files(path, access, *, folder=False):
        if folder and access == winfile.FILE_ADD_FILE:
            raise denied()
        return real(path, access, folder=folder)

    monkeypatch.setattr(winfile, "can_open", refuse_files)
    report = report_of(board)
    assert has(report, FAIL, "הרשאת כתיבה (בדיקה מקדימה, בלי ליצור דבר)") and has(report, INFO, "קבצי בדיקה")
    assert list(board.iterdir()) == []  # the empty `_probe` this run made is gone again


def test_a_probe_folder_that_was_there_is_not_cleaned_up_after_a_refused_dry_run(board, deny_create):
    (board / "_probe").mkdir()
    deny_create(board / "_probe")
    assert not has(report_of(board), INFO, "קבצי בדיקה")  # nothing was made, so nothing is claimed to be deleted
    assert (board / "_probe").is_dir()


def test_a_probe_folder_made_by_another_run_a_moment_ago_is_not_a_refusal(board, monkeypatch):
    real = probe._names
    calls = []

    def stale(folder):  # the first listing of the board was taken before the other run made `_probe`
        calls.append(folder)
        if len(calls) == 1:
            (board / "_probe").mkdir()
            return set()
        return real(folder)

    monkeypatch.setattr(probe, "_names", stale)
    report = report_of(board)
    assert has(report, PASS, "הרשאת כתיבה (בדיקה מקדימה, בלי ליצור דבר)") and not has(report, FAIL, "הרשאת כתיבה")
    assert (board / "_probe").is_dir()  # that one is the other run's: this run does not remove it


def test_the_write_permission_row_names_the_folder_that_was_really_checked(board):
    assert f"אפשר ליצור קבצים ב-{probe._ltr(board / '_probe')}" in report_of(board)


def test_a_denied_subfolder_is_not_called_a_view_only_account(board, deny_create):
    own = board / "_probe" / HOST_USER
    own.mkdir(parents=True)
    deny_create(own, "AD")  # files may be added, folders may not
    report = report_of(board)
    assert has(report, PASS, "יצירה, כתיבה, flush וסגירה") and has(report, FAIL, "יצירת תיקיית משנה")
    assert "ולכן אפשר רק לצפות" not in report and "קוד Win32 5" in report
    assert has(report, PARTIAL, "מבנה ההרשאות של הלוח") and "לא הוכרע: יצירת תיקיית משנה" in report


def test_the_sub_folder_check_uses_a_new_name_so_an_old_leftover_cannot_pass_for_it(board, deny_create):
    own = board / "_probe" / HOST_USER
    (own / "shard-test").mkdir(parents=True)  # what the first version of this probe left behind
    deny_create(own, "AD")
    assert has(report_of(board), FAIL, "יצירת תיקיית משנה")  # the old folder's name is taken, so it used to pass


@pytest.mark.parametrize("step", ["shard", "retry"])
def test_a_failed_sub_folder_or_retry_is_a_fact_and_the_decision_is_not_a_go(board, monkeypatch, step):
    real_mkdir, real_create = os.mkdir, probe._create

    def mkdir(path, *args, **kwargs):
        if step == "shard" and str(path).endswith(".shard"):
            raise denied()
        real_mkdir(path, *args, **kwargs)

    def create(path, data):
        if step == "retry" and str(path).endswith(".att1"):
            raise denied()
        real_create(path, data)

    monkeypatch.setattr(os, "mkdir", mkdir)
    monkeypatch.setattr(probe, "_create", create)
    state, report = probe._execute(str(board), "", (1,), "start", 120, (60,), None, None)
    assert state.facts["next_files"] is False
    assert has(report, FAIL, "יצירת תיקיית משנה" if step == "shard" else "קובץ חתוך ושליחה חוזרת בשם חדש")
    assert has(report, PARTIAL, "מבנה ההרשאות של הלוח") and "לא הוכרע: יצירת תיקיית משנה או שליחה חוזרת" in report
    assert "הכול עובד" not in report and list(board.iterdir()) == []


def test_a_sub_folder_and_a_retry_that_work_are_a_fact_too(board):
    state, _ = probe._execute(str(board), "", (1,), "start", 120, (60,), None, None)
    assert state.facts["next_files"] is True


def test_a_path_that_is_too_long_for_windows_is_named_as_the_cause_and_nothing_is_made(board, monkeypatch):
    monkeypatch.setattr(probe, "MAX_PATH", len(str(board)) + 20)  # shorter than the longest name of the probe
    report = report_of(board)
    assert has(report, FAIL, "אורך הנתיב") and "ואין זו תיקייה חסרה" in report
    assert has(report, SKIP, "יצירת קובץ, הקשחה ובעלות") and "לא נוצר דבר." in detail_of(report, "יצירת קובץ, הקשחה ובעלות")
    assert not has(report, PASS, "יצירה, כתיבה") and not has(report, FAIL, "הרשאת כתיבה")  # not taken for a viewer
    assert has(report, SKIP, "מבנה ההרשאות של הלוח") and "בחשבון צופה" not in report and list(board.iterdir()) == []


@pytest.mark.parametrize(("spare", "stops"), [(12, True), (13, False)])
@pytest.mark.parametrize("probe_folder_is_there", [False, True])
def test_a_folder_name_that_is_too_long_stops_before_anything_is_made_not_when_a_file_would_fail(
    board, monkeypatch, spare, stops, probe_folder_is_there
):
    """Windows refuses a new FOLDER from 248 characters (MAX_PATH - 12), 12 before it refuses a file: the longest
    folder of the probe (the .shard one) is what is measured, and at the same point whether `_probe` exists or not."""
    if probe_folder_is_there:
        (board / "_probe").mkdir()
    deepest = len(str(board)) + len("\\_probe\\") + len(HOST_USER) + 1 + len("probe-YYYYMMDD-HHMMSS-xxxx.shard")
    monkeypatch.setattr(probe, "MAX_PATH", deepest + spare)
    report = report_of(board)
    assert has(report, FAIL, "אורך הנתיב") is stops
    assert has(report, PASS, "יצירה, כתיבה") is not stops
    if stops:
        assert list(board.rglob("*")) == ([board / "_probe"] if probe_folder_is_there else [])


def test_the_path_limit_is_the_one_of_windows():
    assert probe.MAX_PATH == 260  # a file path of 260 is refused; a folder path 12 characters earlier


def test_the_extended_length_form_is_not_held_to_the_path_limit(board, monkeypatch):
    monkeypatch.setattr(probe, "MAX_PATH", len(str(board)) + 20)
    report = report_of("\\\\?\\" + str(board))
    assert has(report, PASS, "יצירה, כתיבה, flush וסגירה") and not has(report, FAIL, "אורך הנתיב")


def test_a_relative_folder_is_measured_by_its_full_path(board, monkeypatch):
    monkeypatch.chdir(board)
    monkeypatch.setattr(probe, "MAX_PATH", len(str(board)) + 20)  # the full path is too long, the typed "." is not
    report = report_of(".")
    assert has(report, FAIL, "אורך הנתיב") and list(board.iterdir()) == []


@pytest.mark.parametrize("where", ["missing", "file"])
def test_a_folder_that_cannot_be_read_stops_before_anything_is_written(tmp_path, where):
    target = tmp_path / "nope"
    if where == "file":
        target.write_bytes(b"x")
    report = report_of(target)
    assert has(report, FAIL, "קריאה ורשימת קבצים")
    assert has(report, SKIP, "בדיקות הכתיבה וההקשחה") and "לא נוצר דבר" in report
    assert not (tmp_path / "nope" / "_probe").exists()
    assert "בתיקיית log נעשתה קריאה בלבד" not in report  # the hardening check never ran: nothing to say about its scope
    if where == "missing":
        assert "התיקייה או הקובץ לא נמצאו. ייתכן שהנתיב שגוי, שהם נמחקו, או שאין לך הרשאה אליהם." in report


def test_the_progress_lines_and_the_cancel_flag(board):
    cancel = threading.Event()
    cancel.set()
    report = report_of(board, cancel=cancel)
    assert "עברו 0, נכשלו 0" in report and list(board.iterdir()) == []  # stopped before the first step
    assert "בדיקות שהורצו: אף אחת" in report and "הריצה הופסקה ידנית לפני סופה" in report
    assert "בדיקה 1 (הרשאות ותיקיית הלוח): נבחרה אך לא התחילה" in report
    assert "בתיקיית log נעשתה קריאה בלבד" not in report  # suite 1 never started: nothing to say about its scope


def test_a_stop_during_the_reading_steps_creates_nothing(board):
    cancel = threading.Event()
    report = report_of(board, cancel=cancel, progress=lambda text: cancel.set())  # stopped at the very first line
    assert list(board.iterdir()) == []  # no `_probe`, no test file: the one check before the first create
    assert has(report, SKIP, "בדיקות הכתיבה וההקשחה") and "לא נוצר דבר: הריצה הופסקה." in report
    assert has(report, SKIP, "מבנה ההרשאות של הלוח") and "הריצה הופסקה ידנית לפני סופה" in report


@pytest.fixture
def five_codes(monkeypatch):
    """Fakes the answers of the checks that decide the hardening of a file: the five re-opens {access right: Win32
    code or 0}, plus "rename" and "delete" (the real rename and the real delete of the spare file). Fault injection:
    a real create-only folder would leave files that nobody but an administrator can delete."""
    real_open, real_rename, real_remove = winfile.can_open, os.rename, os.remove
    answers: dict = {"rename": 5, "delete": 5}

    def fake_open(path, access, *, folder=False):
        if folder:
            return real_open(path, access, folder=True)
        if answers.get(access, 0):
            raise denied(answers[access])

    def fake_rename(source, target):
        if str(target).endswith(".renamed") and answers["rename"]:
            raise denied(answers["rename"])
        real_rename(source, target)

    def fake_remove(path):
        if str(path).endswith(".del") and answers["delete"]:
            raise denied(answers["delete"])
        real_remove(path)

    monkeypatch.setattr(winfile, "can_open", fake_open)
    monkeypatch.setattr(os, "rename", fake_rename)
    monkeypatch.setattr(os, "remove", fake_remove)
    return answers


ALL_FIVE = (winfile.FILE_WRITE_DATA, winfile.FILE_APPEND_DATA, winfile.DELETE, winfile.WRITE_DAC, winfile.WRITE_OWNER)
# (the right, its value in winnt.h, the label in the row, how the row says "refused": feminine or masculine)
RIGHTS = [(winfile.FILE_WRITE_DATA, 0x2, "כתיבה לקובץ קיים", "נדחתה"), (winfile.FILE_APPEND_DATA, 0x4, "הוספה לקובץ קיים", "נדחתה"),
          (winfile.DELETE, 0x10000, "מחיקה", "נדחתה"), (winfile.WRITE_DAC, 0x40000, "שינוי הרשאות", "נדחה"),
          (winfile.WRITE_OWNER, 0x80000, "שינוי בעלים", "נדחה")]  # fmt: skip
TITLE = "הקשחת התיקייה (אי אפשר לשנות קובץ אחרי יצירתו)"


def test_all_five_reopens_refused_is_a_hardened_folder(board, five_codes):
    five_codes.update(dict.fromkeys(ALL_FIVE, 5))
    report = report_of(board)
    assert has(report, PASS, TITLE) and has(report, PASS, "מבנה ההרשאות של הלוח")
    assert ("כתיבה לקובץ קיים: נדחתה; הוספה לקובץ קיים: נדחתה; מחיקה: נדחתה; שינוי הרשאות: נדחה; שינוי בעלים: נדחה; "
            "שינוי שם: נדחה; מחיקה בפועל: נדחתה; יצירה מחדש באותו שם: נדחתה") in report  # each word agrees with its label
    assert "מבנה A" in report and "בחשבון זה בלבד" in report
    assert "השלמת הקובץ החתוך נדחתה, כמצופה" in report and "אפשר להשלים קובץ חתוך" not in report
    assert "בתיקיית log נעשתה קריאה בלבד" in report  # what the hardening check did not look at
    assert "Full control" in report and "מנהל דומיין" not in report


@pytest.mark.parametrize(
    ("label", "code", "words"),
    [("מחיקה בפועל", 5, "נדחתה"), ("שינוי שם", 5, "נדחה"), ("כתיבה לקובץ קיים", 5, "נדחתה"), ("הוספה לקובץ קיים", 5, "נדחתה"),
     ("מחיקה", 5, "נדחתה"), ("שינוי הרשאות", 5, "נדחה"), ("שינוי בעלים", 5, "נדחה"), ("שינוי שם", 0, "מותר"),
     ("מחיקה בפועל", 0, "מותרת"), ("כתיבה לקובץ קיים", 0, "מותרת"), ("מחיקה", 32, probe._failure(32))],
)  # fmt: skip
def test_a_refusal_takes_the_gender_of_what_was_refused(label, code, words):
    assert probe._verdict(label, code) == words


def test_the_winnt_values_of_the_five_access_rights():
    assert [right for right, *_ in RIGHTS] == [value for _, value, *_ in RIGHTS]  # not a bit of another right


@pytest.mark.parametrize(("right", "value", "label", "refused"), RIGHTS)
def test_each_reopen_is_asked_with_its_own_right_and_its_own_label(board, five_codes, right, value, label, refused):
    five_codes.update(dict.fromkeys(ALL_FIVE, 0))
    five_codes[right] = 5  # only this one is refused: the row must name it, and no other
    detail = detail_of(report_of(board), TITLE)
    assert f"{label}: {refused}" in detail
    assert all(f"{other}: מותר" in detail for _, _, other, _ in RIGHTS if other != label)


def test_a_hardened_folder_keeps_the_spare_file_it_could_not_delete_and_says_so(board, five_codes):
    five_codes.update(dict.fromkeys(ALL_FIVE, 5))
    report = report_of(board)
    assert has(report, INFO, "קבצי בדיקה שנשארו")
    (left,) = (p for p in board.rglob("*") if p.is_file())  # only the spare file: every other file went
    assert left.suffix == ".del" and left.parent.parent.name == "_probe"


@pytest.mark.parametrize(("right", "value", "label", "refused"), RIGHTS)
def test_one_reopen_that_works_means_the_folder_is_not_hardened(board, five_codes, right, value, label, refused):
    five_codes.update(dict.fromkeys(ALL_FIVE, 5))
    five_codes[right] = 0  # e.g. the hole of a missing OWNER RIGHTS entry: the creator may rewrite the DACL
    report = report_of(board)
    assert has(report, FAIL, TITLE) and f"{label}: מותר" in report
    assert has(report, PARTIAL, "מבנה ההרשאות של הלוח")
    detail = detail_of(report, TITLE)
    assert "אם לחשבון הזה יש Full control בתיקייה" in detail and "Board-Admins" in detail
    assert "מנהל דומיין" not in report and not list(board.rglob("*.del"))  # no spare file was needed


@pytest.mark.parametrize("what", ["rename", "delete"])
def test_a_rename_or_a_delete_that_works_means_the_folder_is_not_hardened(board, five_codes, what):
    five_codes.update(dict.fromkeys(ALL_FIVE, 5))  # every re-open refused, but the folder itself allows the rename or delete
    five_codes[what] = 0
    report = report_of(board)
    assert has(report, FAIL, TITLE) and ("שינוי שם: מותר" if what == "rename" else "מחיקה בפועל: מותר") in report
    assert has(report, PARTIAL, "מבנה ההרשאות של הלוח")


def test_a_rename_that_worked_is_put_back(board, five_codes):
    five_codes.update(dict.fromkeys(ALL_FIVE, 5))
    five_codes["rename"] = 0
    report = report_of(board)
    assert has(report, PASS, "בעלות על הקובץ שנוצר") and list(board.iterdir()) == []  # found again under its name


def test_a_rename_that_cannot_be_put_back_is_removed_under_its_new_name(board, five_codes, monkeypatch):
    five_codes.update(dict.fromkeys(ALL_FIVE, 5))
    five_codes["rename"] = 0
    renaming = os.rename

    def rename(source, target):
        if str(source).endswith(".renamed"):
            raise denied()
        renaming(source, target)

    monkeypatch.setattr(os, "rename", rename)
    report = report_of(board)
    assert "יצירה מחדש באותו שם: לא נדחתה כמצופה" in report  # the old name was free again, so the re-create worked
    assert list(board.iterdir()) == []  # the file under its new name was still removed


def test_a_spare_file_that_cannot_be_made_leaves_the_question_open(board, five_codes, monkeypatch):
    five_codes.update(dict.fromkeys(ALL_FIVE, 5))
    real = probe._create

    def create(path, data):
        if path.endswith(".del"):
            raise denied(5)
        real(path, data)

    monkeypatch.setattr(probe, "_create", create)
    assert has(report_of(board), PARTIAL, TITLE)


def test_a_file_held_by_another_program_leaves_the_question_open(board, five_codes):
    five_codes.update(dict.fromkeys(ALL_FIVE, 5))
    five_codes[winfile.DELETE] = 32  # sharing violation
    report = report_of(board)
    assert has(report, PARTIAL, TITLE) and "לא הוכרע" in report
    assert has(report, PARTIAL, "מבנה ההרשאות של הלוח") and "מבנה A" not in report  # undecided is no go


def test_an_elevated_administrator_cannot_say_whether_the_folder_is_hardened(board, five_codes, monkeypatch):
    five_codes.update(dict.fromkeys(ALL_FIVE, 5))
    monkeypatch.setattr(winfile, "is_elevated_admin", lambda: True)
    report = report_of(board)
    assert has(report, SKIP, TITLE) and has(report, PARTIAL, "הרצה בהרשאות מנהל מערכת")
    assert has(report, PARTIAL, "מבנה ההרשאות של הלוח") and "מבנה A" not in report


def test_a_create_that_fails_after_a_passing_dry_run_is_reported(board, monkeypatch):
    def refuse(path, data):
        raise denied()

    monkeypatch.setattr(probe, "_create", refuse)
    report = report_of(board)
    assert has(report, FAIL, "יצירה, כתיבה, flush וסגירה") and "הבדיקה המקדימה עברה אבל היצירה בפועל נכשלה" in report
    assert has(report, FAIL, "מבנה ההרשאות של הלוח") and list(board.iterdir()) == []


def test_bytes_that_read_back_differently_stop_the_decision(board, monkeypatch):
    monkeypatch.setattr(probe, "_read", lambda path, unbuffered=False: b"not what was written")
    report = report_of(board)
    assert has(report, FAIL, "קריאה חוזרת באותם בתים") and "עצרו" in report


def test_a_read_back_that_fails_is_not_taken_for_bytes_that_differ(board, monkeypatch):
    def busy(path, unbuffered=False):
        raise OSError(0, "sharing", None, 32)  # an antivirus scan holds the file

    monkeypatch.setattr(probe, "_read", busy)
    report = report_of(board)
    assert has(report, FAIL, "קריאה חוזרת באותם בתים") and has(report, PARTIAL, "מבנה ההרשאות של הלוח")
    assert "עצרו" not in report and "הקריאה החוזרת של הקובץ שנכתב נכשלה" in report


def test_a_completion_check_that_fails_for_another_reason_is_not_called_not_hardened(board, monkeypatch):
    real = winfile.can_open

    def held(path, access, *, folder=False):
        if str(path).endswith(".att0"):
            raise OSError(0, "sharing", None, 32)
        return real(path, access, folder=folder)

    monkeypatch.setattr(winfile, "can_open", held)
    report = report_of(board)
    assert has(report, PASS, "קובץ חתוך ושליחה חוזרת בשם חדש") and "לא הוכרע אם אפשר להשלים קובץ חתוך" in report
    assert "אפשר להשלים קובץ חתוך (הלוח לא מוקשח)" not in report


def test_an_unbuffered_read_that_fails_is_a_partial_result(board, monkeypatch):
    real = probe._read

    def read(path, unbuffered=False):
        if unbuffered:
            raise OSError(22, "invalid", None, 87)
        return real(path)

    monkeypatch.setattr(probe, "_read", read)
    assert has(report_of(board), PARTIAL, "קריאה חוזרת באותם בתים")


def test_an_owner_that_is_not_the_user_is_a_partial_result(board, monkeypatch):
    monkeypatch.setattr(winfile, "owner_of", lambda path: "BUILTIN\\Administrators (S-1-5-32-544)")
    report = report_of(board)
    assert has(report, PARTIAL, "בעלות על הקובץ שנוצר") and "לא יעבוד" in report


def test_an_owner_whose_account_number_only_starts_like_the_users_is_not_the_user(board, monkeypatch):
    sid = winfile.user_sid()
    monkeypatch.setattr(winfile, "owner_of", lambda path: f"CORP\\someone ({sid}2)")  # RID 1104 against 11042
    assert has(report_of(board), PARTIAL, "בעלות על הקובץ שנוצר")


def test_a_refused_owner_lookup_is_not_checked_and_not_an_internal_error(board, monkeypatch):
    def refused(path):
        raise denied()

    monkeypatch.setattr(winfile, "owner_of", refused)
    report = report_of(board)
    assert has(report, SKIP, "בעלות על הקובץ שנוצר") and "שגיאה פנימית" not in report


@pytest.mark.parametrize(
    ("flags", "status", "words"),
    [(0x0, PASS, ["ידני"]), (0x10, PARTIAL, ["אוטומטי למסמכים"]), (0x20, PARTIAL, ["אוטומטי לתוכניות"]),
     (0x30, PASS, ["מושבת"]), (0x31, PARTIAL, ["DFS: כן"]), (0x2, PARTIAL, ["DFS: כן"]),
     (0x830, PASS, ["הסתרת תיקיות לפי הרשאה: כן"])],
)  # fmt: skip
def test_the_share_settings_are_read_for_a_server_path(board, monkeypatch, flags, status, words):
    monkeypatch.setattr(winfile, "canonical_path", lambda path: ("unc", "\\\\srv\\share\\Board"))
    monkeypatch.setattr(winfile, "share_flags", lambda unc: flags)
    report = report_of(board)
    assert has(report, status, "הגדרות השיתוף (Offline Files, DFS)")
    assert all(word in report for word in words) and has(report, PASS, "נתיב")


def test_share_settings_that_the_server_will_not_give_are_not_tested(board, monkeypatch):
    monkeypatch.setattr(winfile, "canonical_path", lambda path: ("mapped", "\\\\srv\\share\\Board"))

    def refuse(unc):
        raise denied()

    monkeypatch.setattr(winfile, "share_flags", refuse)
    report = report_of(board)
    assert has(report, SKIP, "הגדרות השיתוף (Offline Files, DFS)") and "הכונן הממופה" in report


def test_a_local_folder_has_no_share_settings(board):
    assert "הגדרות השיתוף" not in report_of(board)


def test_a_share_of_this_very_pc_is_no_server_and_is_marked_like_a_local_drive(monkeypatch):
    def refused(folder):  # no call to any share: the path is only looked at, then the listing fails at once
        raise OSError(0, "gone", None, 53)

    monkeypatch.setattr(probe, "_names", refused)
    report = report_of("\\\\localhost\\board\\x")
    assert has(report, PARTIAL, "נתיב") and "כונן מקומי" in report and not has(report, PASS, "נתיב")
    assert "הגדרות השיתוף" not in report  # a share of this PC is not asked for its server settings


def test_a_scratch_share_of_this_very_pc_is_marked_as_not_measuring_a_server():
    cancel = threading.Event()
    cancel.set()  # nothing runs: only the check of the folder's kind that the decision reports
    report = report_of(scratch="\\\\127.0.0.1\\scratch\\x", suites=(4,), cancel=cancel)
    assert has(report, PARTIAL, "תיקיית הניסוי בכונן מקומי") and "אינם מודדים שרת" in report


def test_an_existing_log_folder_is_looked_at_without_changing_it(board, monkeypatch):
    shard = board / "log" / "0002"
    shard.mkdir(parents=True)
    (board / "log" / "tmp").mkdir()  # not a shard: ignored
    for name in ("a.csv", "b.csv", "c.csv"):
        (shard / name).write_bytes(b"x")
    sid = winfile.user_sid()
    monkeypatch.setattr(winfile, "owner_of", lambda path: f"X\\me ({sid})" if path.endswith("b.csv") else "X\\other (S-1-5-21-1)")
    before = sorted(p.name for p in shard.iterdir())
    report = report_of(board)
    assert has(report, PASS, "קריאה בתיקיית log הקיימת") and "3 קבצים" in report and "0002" in report
    assert "בעלים של קובץ שלך" in report and sorted(p.name for p in shard.iterdir()) == before


def test_the_log_look_reads_the_newest_shard_and_asks_for_at_most_20_owners(board, monkeypatch):
    for shard in ("0001", "0002"):
        (board / "log" / shard).mkdir(parents=True)
        for number in range(50):
            (board / "log" / shard / f"f{number:02d}.csv").write_bytes(b"x")
    asked = []

    def owner(path):
        if str(board / "log") in path:  # the run also asks for the owner of its own probe file
            asked.append(path)
        return "X\\other (S-1-5-21-1)"

    monkeypatch.setattr(winfile, "owner_of", owner)
    report = report_of(board)
    assert "50 קבצים בתיקייה" in report
    assert len(asked) == 20 and {os.path.basename(os.path.dirname(p)) for p in asked} == {"0002"}


def test_in_the_log_a_colliding_account_and_a_refused_lookup_are_not_the_users_file(board, monkeypatch):
    shard = board / "log" / "0001"
    shard.mkdir(parents=True)
    for name in ("a.csv", "b.csv"):
        (shard / name).write_bytes(b"x")
    sid = winfile.user_sid()

    def owner(path):
        if path.endswith("a.csv"):
            raise denied()
        return f"X\\other ({sid}2)"

    monkeypatch.setattr(winfile, "owner_of", owner)
    report = report_of(board)
    assert has(report, PASS, "קריאה בתיקיית log הקיימת") and "אין קובץ של המשתמש הזה" in report


def test_a_count_of_one_is_said_in_the_singular(board):
    (board / "log" / "0001").mkdir(parents=True)
    (board / "log" / "0001" / "a.csv").write_bytes(b"x")  # the board holds one item, the shard one file
    report = report_of(board)
    assert "פריט אחד," in report and "קובץ אחד בתיקייה" in report and "1 פריטים" not in report and "1 קבצים" not in report


@pytest.mark.parametrize("layout", ["none", "empty"])
def test_a_missing_or_empty_log_folder_is_only_information(board, layout):
    if layout == "empty":
        (board / "log").mkdir()
    assert has(report_of(board), INFO, "קריאה בתיקיית log הקיימת")


# ------------------------------------------------------------------------------------------------ suite 2


def test_suite_2_measures_2000_files_and_deletes_them_again(scratch):
    report = report_of(scratch=scratch, suites=(2,))
    assert "2,000 קבצים של 450 בתים" in detail_of(report, "יצירת קבצים")
    for title in ("רשימת 500 שמות", "רשימת 2,000 שמות", "קריאת 200 קבצים", "ניקוי"):
        assert has(report, INFO, title), title
    assert has(report, PASS, "רשימה חוזרת של 2,000 שמות") and "הסף המוצע" in report
    assert list(scratch.iterdir()) == []


def test_suite_2_in_a_folder_it_cannot_write_to_says_so(scratch, deny_create):
    deny_create(scratch)
    report = report_of(scratch=scratch, suites=(2,))
    assert has(report, FAIL, "תיקיית הניסוי") and list(scratch.iterdir()) == []


@pytest.mark.parametrize(("suite", "role", "title"), [(3, "start", "תיקיית ההתכתבות"), (3, "answer", "תיקיית ההתכתבות"),
                                                     (4, "start", "תיקיית הניסוי")])  # fmt: skip
def test_suites_3_and_4_in_a_folder_they_cannot_write_to_say_so(scratch, monkeypatch, suite, role, title):
    real_makedirs, real_mkdir = os.makedirs, os.mkdir

    def makedirs(path, *args, **kwargs):  # fault injection: a folder where this account may add nothing
        if str(path).startswith(str(scratch)):
            raise denied()
        real_makedirs(path, *args, **kwargs)

    def mkdir(path, *args, **kwargs):
        if str(path).startswith(str(scratch)):
            raise denied()
        real_mkdir(path, *args, **kwargs)

    monkeypatch.setattr(os, "makedirs", makedirs)
    monkeypatch.setattr(os, "mkdir", mkdir)
    report = report_of(scratch=scratch, suites=(suite,), role=role, seconds=1, recheck=(), cancel=stop_after(20))
    assert has(report, FAIL, title) and "קוד Win32 5" in report and list(scratch.iterdir()) == []


def test_a_failed_eight_thread_read_in_suite_2_is_not_a_pass(scratch, monkeypatch, plain_files):
    real = probe._read

    def read(path, unbuffered=False):
        if int(os.path.basename(path)[1:6]) >= 200:  # the sample of the 8 threads: f00200 to f00399
            raise denied()
        return real(path, unbuffered)

    monkeypatch.setattr(probe, "_read", read)
    report = report_of(scratch=scratch, suites=(2,))
    assert has(report, FAIL, "קריאת 200 קבצים") and has(report, SKIP, "קריאת 200 קבצים בשמונה חוטים")
    assert not has(report, PASS, "קריאת 200 קבצים בשמונה חוטים") and list(scratch.iterdir()) == []


def test_a_stop_while_the_2000_files_are_made_is_partial_and_measures_nothing(scratch, plain_files):
    cancel = threading.Event()
    report = report_of(scratch=scratch, suites=(2,), cancel=cancel,
                       progress=lambda text: cancel.set() if "נוצרו 250 מתוך" in text else None)  # fmt: skip
    assert has(report, PARTIAL, "יצירת קבצים") and "2,000 קבצים של 450 בתים" not in report
    assert "רשימת 500 שמות" not in report and has(report, SKIP, "רשימה חוזרת של 2,000 שמות")
    assert list(scratch.iterdir()) == []


def test_a_scratch_folder_that_vanishes_in_suite_2_is_not_called_the_board_folder(scratch, monkeypatch, plain_files):
    real, calls = probe._names, []

    def names(folder):
        calls.append(folder)
        if len(calls) == 3:  # the first listing of the 2,000 names: the folder is gone
            shutil.rmtree(folder)
        return real(folder)

    monkeypatch.setattr(probe, "_names", names)
    report = report_of(scratch=scratch, suites=(2,))
    assert has(report, FAIL, "רשימת 2,000 שמות") and "התיקייה או הקובץ לא נמצאו" in report
    assert "תיקיית הלוח לא נמצאה" not in report  # the board folder is not what vanished


def test_a_failed_or_short_listing_in_suite_2_is_not_a_measurement(scratch, monkeypatch):
    real, calls = probe._names, []

    def names(folder):
        calls.append(folder)
        return {"f00000.csv"} if len(calls) in (3, 4) else real(folder)  # the two listings of the 2,000 names

    monkeypatch.setattr(probe, "_names", names)
    report = report_of(scratch=scratch, suites=(2,))
    assert has(report, FAIL, "רשימת 2,000 שמות") and "מספר השמות שנמצאו 1, צפוי 2,000" in report
    assert has(report, INFO, "רשימת 500 שמות") and has(report, SKIP, "רשימה חוזרת של 2,000 שמות")
    assert not has(report, PASS, "רשימה חוזרת של 2,000 שמות")


def test_a_listing_that_raises_in_suite_2_is_not_a_fast_pass_either(scratch, monkeypatch):
    real, calls = probe._names, []

    def names(folder):
        calls.append(folder)
        if len(calls) in (3, 4):
            raise OSError(0, "gone", None, 64)
        return real(folder)

    monkeypatch.setattr(probe, "_names", names)
    report = report_of(scratch=scratch, suites=(2,))
    assert has(report, FAIL, "רשימת 2,000 שמות") and "קוד Win32 64" in report and not has(report, PASS, "רשימה חוזרת")


def test_a_scratch_folder_on_a_local_drive_is_marked_as_not_measuring_a_server(scratch):
    report = report_of(scratch=scratch, suites=(4,), seconds=1, recheck=())
    assert has(report, PARTIAL, "תיקיית הניסוי בכונן מקומי") and "אינם מודדים שרת" in report
    assert "== החלטה" in report and report.index("תיקיית הניסוי בכונן מקומי") < report.index("== בדיקה 4")


def test_a_scratch_folder_on_a_server_path_gets_no_such_mark(scratch, monkeypatch):
    monkeypatch.setattr(winfile, "canonical_path", lambda path: ("unc", "\\\\srv\\share\\Scratch"))
    assert "בכונן מקומי" not in report_of(scratch=scratch, suites=(4,), seconds=1, recheck=())


# ------------------------------------------------------------------------------------------------ suite 3


def run_in_thread(box: dict, key: str, **kwargs) -> threading.Thread:
    thread = threading.Thread(target=lambda: box.__setitem__(key, probe.run(**kwargs)), daemon=True)
    thread.start()
    return thread


def stop_after(seconds: float, cancel: threading.Event | None = None) -> threading.Event:
    """A cancel flag (`cancel`, or a new one) that also sets itself after `seconds`: the safety net of a test that
    should end by itself. Never a default argument (it would start its timer when the module is imported)."""
    cancel = cancel or threading.Event()
    timer = threading.Timer(seconds, cancel.set)
    timer.daemon = True
    timer.start()
    return cancel


SAFETY = 60  # seconds after which a ping-pong test stops its runs: a broken answering PC fails the test, never hangs it


def pingpong(scratch, *, start_cancel=None, progress=None, answer_cancel=None, wait=0.2,
             adopted=None) -> tuple[str, str]:  # fmt: skip
    """An answering PC in a thread, then a starting PC in this one; returns (the start report, the answer report).
    `adopted`: a file that shows the answering PC has taken a start file (waited for instead of just `wait`). The
    answering PC is always stopped at the end, so that no polling thread outlives the test."""
    box: dict = {}
    answer_cancel = stop_after(SAFETY, answer_cancel)
    answering = run_in_thread(box, "answer", folder="", scratch=str(scratch), suites=(3,), role="answer", cancel=answer_cancel)
    time.sleep(wait)
    deadline = time.monotonic() + 10
    while adopted is not None and not adopted.exists() and time.monotonic() < deadline:
        time.sleep(0.01)
    started = report_of(scratch=scratch, suites=(3,), role="start", cancel=stop_after(SAFETY, start_cancel), progress=progress)
    time.sleep(0.3)  # the answering PC sees the end of the session (or the lack of it) by itself
    answer_cancel.set()
    answering.join(30)
    assert not answering.is_alive()
    return started, box["answer"]


def test_the_ping_pong_between_two_runs_reports_how_soon_files_and_folders_are_seen(scratch):
    box: dict = {}
    answering = run_in_thread(box, "answer", folder="", scratch=str(scratch), suites=(3,), role="answer",
                              cancel=stop_after(SAFETY))  # fmt: skip
    time.sleep(0.2)
    starting = run_in_thread(box, "start", folder="", scratch=str(scratch), suites=(3,), role="start",
                             cancel=stop_after(SAFETY))  # fmt: skip
    starting.join(SAFETY + 30)  # both end by themselves; the safety stop only turns a hang into a failure
    answering.join(SAFETY + 30)
    assert not starting.is_alive() and not answering.is_alive()
    start, answer = box["start"], box["answer"]
    assert "20 סבבים" in detail_of(start, "נראות (קובץ חדש)") and "20 סבבים" in detail_of(start, "נראות (תיקייה חדשה)")
    assert has(start, PASS, "נראות בין מחשבים (אחוזון 95, בכיוון אחד)") and has(start, SKIP, "קריאה חוזרת שאינה מהמטמון המקומי")
    assert has(answer, PASS, "המחשב עונה") and "40 הודעות" in answer
    assert "נראות בין מחשבים" not in answer.split("== בדיקה 3")[0]  # the answering PC measures nothing, so no verdict
    assert "הריצה הופסקה" not in start and "הריצה הופסקה" not in answer
    assert list(scratch.iterdir()) == []


def test_a_start_that_is_stopped_before_an_answer_is_not_called_a_timeout_and_leaves_nothing(scratch):
    report = report_of(scratch=scratch, suites=(3,), role="start", cancel=stop_after(0.3))
    assert not has(report, FAIL, "המחשב השני לא ענה") and "10 דקות" not in report
    assert "הריצה הופסקה ידנית לפני סופה" in report and "בדיקות שהורצו: 3 (" in report
    assert has(report, SKIP, "נראות בין מחשבים (אחוזון 95, בכיוון אחד)")  # nothing was measured, so nothing passed
    assert list(scratch.iterdir()) == []  # its own go- file is gone, and so is the folder


def test_a_start_that_waited_ten_minutes_says_so_and_removes_its_start_file(scratch, monkeypatch):
    monkeypatch.setattr(probe, "_wait_for", lambda run, folder, name, limit: None)  # no answer, no stop
    report = report_of(scratch=scratch, suites=(3,), role="start")
    assert has(report, FAIL, "המחשב השני לא ענה") and "תוך 10 דקות" in report and "הריצה הופסקה" not in report
    assert list(scratch.iterdir()) == []


def test_an_answer_that_is_stopped_before_a_start_is_not_called_a_timeout(scratch):
    report = report_of(scratch=scratch, suites=(3,), role="answer", cancel=stop_after(0.3))
    assert not has(report, FAIL, "לא התחילה בדיקה במחשב הראשון") and "30 דקות" not in report
    assert "הריצה הופסקה ידנית לפני סופה" in report


def test_an_answer_that_waited_half_an_hour_says_so(scratch, monkeypatch):
    ticks = iter(range(0, 10**6, 400))  # a clock that runs 400 s per look
    monkeypatch.setattr(probe, "time", types.SimpleNamespace(perf_counter=lambda: next(ticks)))
    report = report_of(scratch=scratch, suites=(3,), role="answer")
    assert has(report, FAIL, "לא התחילה בדיקה במחשב הראשון") and "תוך 30 דקות" in report and "הריצה הופסקה" not in report


def test_files_in_a_pingpong_folder_that_are_not_ours_are_never_touched(scratch):
    folder = scratch / "pingpong"
    (folder / "a-emptyfolder").mkdir(parents=True)
    kept = ["a-emptyfolder", "a-report.docx", "b-notes.txt", "go-live-plan.xlsx", "done-list.csv", "ready-to-send.pdf",
            "bye-bye.txt", "keep-me.txt"]  # fmt: skip
    kept += ["go-abcdef.docx", "a-abcdef-f01.bak", "done-abcdef1", "ready-abcdef.txt", "bye-abcdef.txt"]  # begin like our names, but are longer: not ours
    for name in kept[1:]:
        (folder / name).write_text("mine", encoding="utf-8")
    (folder / "go-abcdef").write_bytes(b"x")  # what an earlier run of this suite left: this one is swept
    report_of(scratch=scratch, suites=(3,), role="start", cancel=stop_after(0.3))
    assert sorted(p.name for p in folder.iterdir()) == sorted(kept)


def test_the_answering_pc_does_not_take_a_foreign_go_file_for_a_start(scratch):
    folder = scratch / "pingpong"
    folder.mkdir()
    names = ["go-live-plan.xlsx", "go-abcdef.docx", "ready-abcdef", "done-abcdef", "bye-abcdef", "a-abcdef-f01"]
    for name in names:
        (folder / name).write_text("mine", encoding="utf-8")
    report_of(scratch=scratch, suites=(3,), role="answer", cancel=stop_after(0.3))
    assert sorted(p.name for p in folder.iterdir()) == sorted(names)  # no ready- file was written, nothing answered


@pytest.mark.parametrize("left", [["go-abcdef", "done-abcdef"],
                                  ["go-abcdef", "ready-abcdef", "done-abcdef", "bye-abcdef"],
                                  ["go-abcdef", "ready-abcdef", "a-abcdef-f01", "b-abcdef-f01", "done-abcdef"]])  # fmt: skip
def test_the_answering_pc_does_not_join_a_session_that_is_already_finished(scratch, left):
    folder = scratch / "pingpong"
    folder.mkdir()
    for name in left:
        (folder / name).write_bytes(b"x")
    report = report_of(scratch=scratch, suites=(3,), role="answer", cancel=stop_after(0.3))
    assert sorted(p.name for p in folder.iterdir()) == sorted(left)  # nothing written, nothing answered
    assert not has(report, FAIL, "המחשב העונה לא הצליח לכתוב") and not has(report, PASS, "המחשב עונה")


def test_an_answering_pc_that_is_started_again_joins_its_session_and_old_replies_are_no_failures(scratch):
    folder = scratch / "pingpong"
    folder.mkdir()
    for name in ("go-abcdef", "ready-abcdef", "a-abcdef-f01", "b-abcdef-f01", "a-abcdef-f02"):  # first run's files
        (folder / name).write_bytes(b"x")
    (folder / "a-abcdef-d01").mkdir()
    (folder / "b-abcdef-d01").mkdir()  # a reply that is a folder, there already
    cancel, lines = stop_after(SAFETY), []

    def progress(text):
        lines.append(text)
        if text.startswith("ענה על"):
            cancel.set()  # the first answer ends the test, but the same pass still answers the rest

    report = report_of(scratch=scratch, suites=(3,), role="answer", cancel=cancel, progress=progress)
    assert has(report, PARTIAL, "המחשב עונה") and "ענה על 3 הודעות" in report  # no `done-` file yet: not a PASS
    assert "קוד Win32" not in report and (folder / "b-abcdef-f02").exists()  # f02 was new, the others were there
    assert any(line.endswith(". אם המחשב הראשון נעצר, יש לעצור גם כאן") for line in lines)


def test_an_answering_pc_that_never_sees_the_end_of_the_session_is_only_a_partial_result(scratch):
    folder = scratch / "pingpong"
    folder.mkdir()
    for name in ("go-abcdef", "a-abcdef-f01"):  # a starter that died after its first message: no done- file ever comes
        (folder / name).write_bytes(b"x")
    cancel = stop_after(SAFETY)
    report = report_of(scratch=scratch, suites=(3,), role="answer", cancel=cancel,
                       progress=lambda text: cancel.set() if text.startswith("ענה על") else None)  # fmt: skip
    assert has(report, PARTIAL, "המחשב עונה") and not has(report, PASS, "המחשב עונה")
    assert (folder / "b-abcdef-f01").exists()


def test_an_answering_pc_that_took_a_dead_start_file_follows_the_next_start(scratch):
    folder = scratch / "pingpong"
    folder.mkdir()
    (folder / "go-dead00").write_bytes(b"x")  # a starter that was killed
    started, answered = pingpong(scratch, adopted=folder / "ready-dead00")  # adopted first; the new start sweeps it away
    assert has(started, PASS, "נראות בין מחשבים (אחוזון 95, בכיוון אחד)") and "20 סבבים" in detail_of(started, "נראות (קובץ חדש)")
    assert has(answered, PASS, "המחשב עונה") and "40 הודעות" in answered
    assert list(scratch.iterdir()) == []


def test_a_finished_session_that_was_left_behind_does_not_fool_a_new_answering_pc(scratch):
    folder = scratch / "pingpong"
    folder.mkdir()
    for name in ("go-abcdef", "ready-abcdef", "a-abcdef-f01", "b-abcdef-f01", "done-abcdef", "bye-abcdef"):
        (folder / name).write_bytes(b"x")
    started, answered = pingpong(scratch, wait=0.5)  # the answering PC is first, and must not take the old session
    assert has(started, PASS, "נראות בין מחשבים (אחוזון 95, בכיוון אחד)")
    assert has(answered, PASS, "המחשב עונה") and "40 הודעות" in answered  # (no check of the folder: the sweep of the old
    # files is not one step, and the answering PC may meet it half done; whatever it writes then, the next start sweeps)


def test_a_listing_that_fails_now_and_then_does_not_stop_the_ping_pong(scratch, monkeypatch):
    real, calls = probe._names, itertools.count(1)

    def names(folder):
        if folder.endswith("pingpong") and next(calls) % 3 == 0:
            raise OSError(0, "gone", None, 53)  # the share blinks on every third look
        return real(folder)

    monkeypatch.setattr(probe, "_names", names)
    started, answered = pingpong(scratch)
    assert has(started, PASS, "נראות בין מחשבים (אחוזון 95, בכיוון אחד)") and has(answered, PASS, "המחשב עונה")
    assert "שגיאה פנימית" not in started and "שגיאה פנימית" not in answered


def test_the_start_removes_its_files_even_when_the_answering_pc_still_holds_the_last_one(scratch, monkeypatch):
    folder = scratch / "pingpong"
    folder.mkdir()
    (folder / "bye-abcdef").write_bytes(b"x")
    (folder / "go-abcdef").write_bytes(b"x")
    real, refused = probe._remove, []

    def busy_at_first(path):
        if os.path.basename(path) == "bye-abcdef" and len(refused) < 2:
            refused.append(path)
            raise OSError(13, "sharing violation", None, 32)  # the answering PC is still closing the file it just wrote
        real(path)

    monkeypatch.setattr(probe, "_remove", busy_at_first)
    probe._forget(str(folder), "abcdef")
    assert len(refused) == 2 and list(scratch.iterdir()) == []


@pytest.mark.parametrize(("code", "passes"), [(32, 5), (5, 1)])
def test_the_removal_is_repeated_only_for_a_sharing_violation_and_only_a_few_times(scratch, monkeypatch, code, passes):
    folder = scratch / "pingpong"
    folder.mkdir()
    (folder / "bye-abcdef").write_bytes(b"x")
    tried = []

    def refuse(path):
        tried.append(path)
        raise OSError(13, "refused", None, code)

    monkeypatch.setattr(probe, "_remove", refuse)
    probe._forget(str(folder), "abcdef")
    assert len(tried) == passes and (folder / "bye-abcdef").exists()  # a refusal (hardened share) costs one pass only


def test_the_start_removes_only_the_names_of_its_own_session_never_a_file_that_merely_contains_it(scratch):
    folder = scratch / "pingpong"
    folder.mkdir()
    for name in ("go-abcdef", "a-abcdef-f01", "notes-abcdef.txt", "go-abcdef.docx", "x-go-abcdef"):
        (folder / name).write_bytes(b"x")
    probe._forget(str(folder), "abcdef")
    assert sorted(path.name for path in folder.iterdir()) == ["go-abcdef.docx", "notes-abcdef.txt", "x-go-abcdef"]


def test_the_start_file_is_removed_first_so_a_finished_session_never_looks_alive(scratch, monkeypatch):
    folder = scratch / "pingpong"
    folder.mkdir()
    for name in ("bye-abcdef", "done-abcdef", "ready-abcdef", "go-abcdef", "a-abcdef-f01"):
        (folder / name).write_bytes(b"x")
    order, real = [], probe._remove
    monkeypatch.setattr(probe, "_remove", lambda path: (order.append(os.path.basename(path)), real(path)))
    probe._forget(str(folder), "abcdef")
    assert order[0] == "go-abcdef" and len(order) == 5 and list(scratch.iterdir()) == []


def test_an_answering_pc_that_answered_nothing_does_not_report_a_pass(scratch, monkeypatch):
    real = probe._make

    def make(path, letter, tag):
        if os.path.basename(path).startswith("a-"):
            raise denied()  # the starting PC cannot write its messages, so it writes its finish file and goes
        real(path, letter, tag)

    monkeypatch.setattr(probe, "_make", make)
    started, answer = pingpong(scratch)
    assert has(started, FAIL, "המחשב המתחיל לא הצליח לכתוב (קובץ חדש)")
    assert has(answer, PARTIAL, "המחשב עונה") and "0 הודעות" in answer and not has(answer, PASS, "המחשב עונה")


def test_a_start_whose_finish_file_cannot_be_written_says_so_and_does_not_wait_for_the_answer(scratch, monkeypatch):
    real = probe._create

    def create(path, data):
        if os.path.basename(path).startswith("done-"):
            raise denied()
        real(path, data)

    monkeypatch.setattr(probe, "_create", create)
    started, answer = pingpong(scratch)
    assert has(started, FAIL, "המחשב המתחיל לא הצליח לכתוב (סיום הבדיקה)") and "קוד Win32 5" in started
    assert detail_of(started, "המחשב המתחיל לא הצליח לכתוב (סיום הבדיקה)").startswith("יש לעצור את המחשב העונה ידנית. ")
    assert has(answer, PARTIAL, "המחשב עונה")  # it never saw the end of the session, so it cannot say PASS


def test_a_lost_ping_pong_round_is_a_failure_in_the_decision_and_no_p95_is_claimed(scratch, monkeypatch):
    real, seen = probe._wait_for, []

    def wait(run, folder, name, limit):
        if name.startswith("b-"):
            seen.append(name)
            if len(seen) == 4:  # the fourth answer never shows up
                return None
        return real(run, folder, name, limit)

    monkeypatch.setattr(probe, "_wait_for", wait)
    started, _ = pingpong(scratch)
    assert has(started, FAIL, "סבב בלי תשובה") and "קובץ חדש" in detail_of(started, "סבב בלי תשובה")
    assert has(started, FAIL, "סבבים בלי תשובה (בדיקה 3)")
    assert not has(started, PASS, "נראות בין מחשבים (אחוזון 95, בכיוון אחד)")
    assert has(started, SKIP, "נראות בין מחשבים (אחוזון 95, בכיוון אחד)")


def test_a_stop_in_the_middle_of_the_rounds_is_not_a_lost_round_and_gives_no_p95(scratch):
    cancel = threading.Event()
    started, _ = pingpong(scratch, start_cancel=cancel,
                          progress=lambda text: cancel.set() if "סבב 3 מתוך" in text else None)  # fmt: skip
    assert "הריצה הופסקה ידנית לפני סופה" in started
    assert not has(started, FAIL, "סבב בלי תשובה") and not has(started, FAIL, "סבבים בלי תשובה (בדיקה 3)")
    assert not has(started, PASS, "נראות בין מחשבים (אחוזון 95, בכיוון אחד)")
    assert has(started, INFO, "נראות (קובץ חדש)")  # what was measured before the stop is still shown
    assert list(scratch.rglob("go-*")) == []  # (a late reply of the answering PC may still lie there: the next start sweeps it)


def fake_answers(monkeypatch, lose: str = "", broken: str = "") -> types.SimpleNamespace:
    """The starting PC with no second PC and a fake clock: every answer is seen exactly 4 s after its message, except
    the one whose name ends with `lose` (never seen); a message of the round letter `broken` cannot be made at all.
    Records `kinds` (what each message was: (round letter, is a folder)), `waited` (the names it looked for) and
    `created` (the names of the files it wrote)."""
    clock, seen = [0.0], types.SimpleNamespace(kinds=[], waited=[], created=[])
    real_make, real_create = probe._make, probe._create

    def wait(run, folder, name, limit):
        seen.waited.append(name)
        if lose and name.endswith(lose):
            return None
        clock[0] += 4.0 if name.startswith("b-") else 0.0
        return 0.0

    def make(path, letter, tag):
        if letter == broken:
            raise OSError(0, "disk full", None, 112)
        real_make(path, letter, tag)
        seen.kinds.append((letter, os.path.isdir(path)))

    def create(path, data):
        seen.created.append(os.path.basename(path))
        real_create(path, data)

    monkeypatch.setattr(probe, "time", types.SimpleNamespace(perf_counter=lambda: clock[0], sleep=time.sleep))
    monkeypatch.setattr(probe, "_wait_for", wait)
    monkeypatch.setattr(probe, "_make", make)
    monkeypatch.setattr(probe, "_create", create)
    return seen


def test_the_one_way_delay_is_half_a_round_trip_and_the_folder_rounds_make_folders(scratch, monkeypatch):
    seen = fake_answers(monkeypatch)
    report = report_of(scratch=scratch, suites=(3,), role="start")
    assert seen.kinds == [("f", False)] * 20 + [("d", True)] * 20
    for title in ("נראות (קובץ חדש)", "נראות (תיקייה חדשה)"):
        assert "חציון 2.000 שניות, אחוזון 95: 2.000 שניות, מקסימום 2.000 שניות" in detail_of(report, title)
    assert "2.000 שניות; הסף המוצע: 30.0 שניות" in detail_of(report, "נראות בין מחשבים (אחוזון 95, בכיוון אחד)")


@pytest.mark.parametrize(("lose", "label"), [("-f04", "קובץ חדש"), ("-d03", "תיקייה חדשה")])
def test_a_lost_round_is_named_by_its_kind(scratch, monkeypatch, lose, label):
    fake_answers(monkeypatch, lose=lose)
    detail = detail_of(report_of(scratch=scratch, suites=(3,), role="start"), "סבב בלי תשובה")
    assert detail.endswith(f"{label}.") and ("תיקייה חדשה" in detail) == (label == "תיקייה חדשה")


def test_a_starter_that_cannot_write_its_start_file_says_so_and_does_not_wait_ten_minutes(scratch, monkeypatch):
    real = probe._create

    def create(path, data):
        if os.path.basename(path).startswith("go-"):
            raise denied()
        real(path, data)

    monkeypatch.setattr(probe, "_create", create)
    report = report_of(scratch=scratch, suites=(3,), role="start", cancel=stop_after(10))  # (safety net: 10 minutes)
    assert has(report, FAIL, "המחשב המתחיל לא הצליח לכתוב") and "קוד Win32 5" in report
    assert "10 דקות" not in report and "הריצה הופסקה" not in report and not has(report, FAIL, "המחשב השני לא ענה")
    assert list(scratch.iterdir()) == []


@pytest.mark.parametrize(("broken", "label"), [("f", "קובץ חדש"), ("d", "תיקייה חדשה")])
def test_a_round_the_starter_could_not_make_is_its_own_failure_and_not_a_lost_round(scratch, monkeypatch, broken, label):
    seen = fake_answers(monkeypatch, broken=broken)
    state, report = probe._execute("", str(scratch), (3,), "start", 120, (60,), None, None)
    assert has(report, FAIL, f"המחשב המתחיל לא הצליח לכתוב ({label})") and "קוד Win32 112" in report
    assert not has(report, FAIL, "סבב בלי תשובה") and not has(report, FAIL, "סבבים בלי תשובה (בדיקה 3)")
    assert state.facts["lost_rounds"] == 0 and has(report, SKIP, "נראות בין מחשבים (אחוזון 95, בכיוון אחד)")
    assert not any(name.startswith("b-") and name.split("-")[2][0] == broken for name in seen.waited)  # nobody was asked


def test_a_stopped_starter_writes_no_done_file_waits_for_no_bye_file_and_still_cleans_up(scratch, monkeypatch):
    seen, cancel = fake_answers(monkeypatch), threading.Event()
    report = report_of(scratch=scratch, suites=(3,), role="start", cancel=cancel,
                       progress=lambda text: cancel.set() if "סבב 3 מתוך" in text else None)  # fmt: skip
    assert "הריצה הופסקה ידנית לפני סופה" in report and not has(report, FAIL, "סבב בלי תשובה")
    assert not any(name.startswith("done-") for name in seen.created)  # it would be deleted at once: nobody could see it
    assert not any(name.startswith("bye-") for name in seen.waited)
    assert list(scratch.iterdir()) == []  # its files and the folder are removed all the same


def test_a_finished_starter_does_write_done_and_wait_for_bye(scratch, monkeypatch):
    seen = fake_answers(monkeypatch)
    report_of(scratch=scratch, suites=(3,), role="start")
    assert [n for n in seen.created if n.startswith("done-")] and [n for n in seen.waited if n.startswith("bye-")]


def test_an_answering_pc_whose_replies_fail_does_not_report_a_pass(scratch, monkeypatch):
    folder = scratch / "pingpong"
    folder.mkdir()
    for name in ("go-abcdef", "a-abcdef-f01", "a-abcdef-f02"):  # (a finished session, with `done-`, is not joined)
        (folder / name).write_bytes(b"x")

    def refuse(path, letter, tag):
        raise denied()

    monkeypatch.setattr(probe, "_make", refuse)
    cancel = stop_after(SAFETY)
    report = report_of(scratch=scratch, suites=(3,), role="answer", cancel=cancel,
                       progress=lambda text: cancel.set() if text.startswith("ענה על") else None)  # fmt: skip
    assert has(report, FAIL, "המחשב עונה") and "תשובות שלא נכתבו: 2 מתוך 2" in report and "קוד Win32 5" in report
    assert not any(p.name.startswith("b-") for p in folder.iterdir())


def test_an_answering_pc_that_cannot_write_its_ready_file_says_so(scratch, monkeypatch):
    (scratch / "pingpong").mkdir()
    ((scratch / "pingpong") / "go-abcdef").write_bytes(b"x")
    real = probe._create

    def create(path, data):
        if os.path.basename(path).startswith("ready-"):
            raise denied()
        real(path, data)

    monkeypatch.setattr(probe, "_create", create)
    report = report_of(scratch=scratch, suites=(3,), role="answer", cancel=stop_after(5))
    assert has(report, FAIL, "המחשב העונה לא הצליח לכתוב") and "קוד Win32 5" in report


# ------------------------------------------------------------------------------------------------ suite 4


def test_a_write_loop_without_a_disturbance_does_not_claim_to_have_tested_the_cable_pull(scratch):
    report = report_of(scratch=scratch, suites=(4,), seconds=5, recheck=(0,))
    assert has(report, PARTIAL, "קבצים שאושרו וגם נמצאו בתיקייה") and "ניסיונות: 5, אושרו: 5, נכשלו: 0" in report
    assert "התנהגות בניתוק לא נבדקה" in report and "כל קובץ שאושר נמצא בתיקייה" in report
    assert has(report, SKIP, "כתיבה שאושרה ואבדה (בדיקה 4)") and not has(report, PASS, "כתיבה שאושרה ואבדה")
    assert has(report, INFO, "בדיקה חוזרת אחרי 0 שניות") and list(scratch.iterdir()) == []


def test_a_write_loop_that_saw_a_stalled_call_and_lost_nothing_passes(scratch, monkeypatch):
    real = probe._create

    def slow(path, data):
        if os.path.basename(path) == "w00002.csv":
            time.sleep(0.15)  # the cable was out and the call hung for a while, then went through
        real(path, data)

    monkeypatch.setattr(probe, "_create", slow)
    monkeypatch.setattr(probe, "STALL", 0.1)
    report = report_of(scratch=scratch, suites=(4,), seconds=5, recheck=())
    assert has(report, PASS, "קבצים שאושרו וגם נמצאו בתיקייה") and has(report, PASS, "כתיבה שאושרה ואבדה (בדיקה 4)")
    assert "התנהגות בניתוק לא נבדקה" not in report
    assert "החסימה הארוכה ביותר: 0.1" in report  # the evidence of the drill is in the row: the longest block


def test_a_write_loop_with_a_failed_write_that_lost_nothing_confirmed_passes(scratch, monkeypatch):
    real = probe._create

    def flaky(path, data):
        if os.path.basename(path) == "w00001.csv":
            raise OSError(110, "gone", None, 64)  # failed and nothing landed
        real(path, data)

    monkeypatch.setattr(probe, "_create", flaky)
    report = report_of(scratch=scratch, suites=(4,), seconds=4, recheck=())
    assert has(report, PASS, "קבצים שאושרו וגם נמצאו בתיקייה") and "ניסיונות: 4, אושרו: 3, נכשלו: 1" in report
    assert has(report, PASS, "כתיבה שאושרה ואבדה (בדיקה 4)")


def test_the_write_loop_tells_a_late_landing_from_a_lost_confirmed_write(scratch, monkeypatch):
    real = probe._create

    def flaky(path, data):
        number = int(os.path.basename(path)[1:6])
        if number == 1:  # the call failed (cable out) but the bytes landed
            real(path, data)
            raise OSError(110, "gone", None, 64)
        if number == 2:  # the call failed and nothing landed
            raise OSError(110, "gone", None, 64)
        real(path, data)
        if number == 3:  # the call was confirmed and the file is not there afterwards
            os.remove(path)

    monkeypatch.setattr(probe, "_create", flaky)
    report = report_of(scratch=scratch, suites=(4,), seconds=5, recheck=())
    assert has(report, FAIL, "קבצים שאושרו וגם נמצאו בתיקייה") and "(אובדן של כתיבה מאושרת): w00003.csv" in report
    assert "ניסיונות: 5, אושרו: 3, נכשלו: 2" in report
    assert "נכתבו אף שדווח ככישלון (צפוי): 1" in report
    assert "קוד Win32 64" in report and "הקובץ נכתב בפועל" in report and "הקובץ לא נכתב" in report
    assert has(report, FAIL, "כתיבה שאושרה ואבדה (בדיקה 4)") and "קובץ אחד" in report


def test_a_write_loop_where_every_write_failed_is_not_a_pass(scratch, monkeypatch):
    def refuse(path, data):
        raise OSError(110, "gone", None, 64)

    monkeypatch.setattr(probe, "_create", refuse)
    report = report_of(scratch=scratch, suites=(4,), seconds=3, recheck=())
    assert has(report, PARTIAL, "קבצים שאושרו וגם נמצאו בתיקייה") and "אושרו: 0, נכשלו: 3" in report
    assert has(report, SKIP, "כתיבה שאושרה ואבדה (בדיקה 4)")
    detail = detail_of(report, "קבצים שאושרו וגם נמצאו בתיקייה")
    assert "אף כתיבה לא אושרה" in detail and "כל קובץ שאושר נמצא" not in detail  # nothing was confirmed, so nothing found
    assert "החסימה הארוכה ביותר:" in detail


@pytest.mark.parametrize(("code", "passes"), [(5, False), (112, False), (32, False), (64, True), (59, True), (1231, True)])
def test_only_a_failure_of_the_network_counts_as_the_cable_pull(scratch, monkeypatch, code, passes):
    real = probe._create

    def flaky(path, data):
        if os.path.basename(path) in ("w00001.csv", "w00003.csv"):
            raise OSError(0, "failed", None, code)  # nothing landed
        real(path, data)

    monkeypatch.setattr(probe, "_create", flaky)
    report = report_of(scratch=scratch, suites=(4,), seconds=5, recheck=())
    assert has(report, PASS if passes else PARTIAL, "קבצים שאושרו וגם נמצאו בתיקייה")  # a denial or a full disk is no cable pull
    assert has(report, PASS if passes else SKIP, "כתיבה שאושרה ואבדה (בדיקה 4)")
    assert ("התנהגות בניתוק לא נבדקה" in report) is not passes and "ניסיונות: 5, אושרו: 3, נכשלו: 2" in report


def test_a_write_that_ran_into_the_time_limit_of_the_probe_counts_as_a_network_failure(scratch, monkeypatch):
    real, loop_calls = probe.attempt, []

    def attempt(fn, timeout=30.0):
        if timeout == 75:  # the writes of the loop
            loop_calls.append(1)
            if len(loop_calls) == 2:
                return winfile.Outcome(winfile.TIMED_OUT, None, 0.01)
        return real(fn, timeout)

    monkeypatch.setattr(probe, "attempt", attempt)
    report = report_of(scratch=scratch, suites=(4,), seconds=4, recheck=())
    assert has(report, PASS, "קבצים שאושרו וגם נמצאו בתיקייה") and "שרת הקבצים לא הגיב בזמן" in report


def test_every_failed_write_of_the_loop_is_listed(scratch, monkeypatch):
    def refuse(path, data):
        raise OSError(110, "gone", None, 64)

    monkeypatch.setattr(probe, "_create", refuse)
    report = report_of(scratch=scratch, suites=(4,), seconds=35, recheck=())
    assert sum(line.startswith(f"{INFO} - שנייה ") for line in report.splitlines()) == 35  # not only the first 30


def test_a_stopped_write_loop_is_marked_and_is_not_a_pass_even_after_a_failure(scratch, monkeypatch):
    real, cancel = probe._create, threading.Event()

    def flaky(path, data):
        if os.path.basename(path) == "w00001.csv":
            raise OSError(110, "gone", None, 64)
        real(path, data)

    monkeypatch.setattr(probe, "_create", flaky)
    report = report_of(scratch=scratch, suites=(4,), seconds=60, recheck=(60,), cancel=cancel,
                       progress=lambda text: cancel.set() if text.startswith("קובץ 4 מתוך") else None)  # fmt: skip
    assert "הריצה הופסקה ידנית לפני סופה" in report and "בדיקות שהורצו: 4 (" in report
    assert has(report, PARTIAL, "קבצים שאושרו וגם נמצאו בתיקייה") and not has(report, PASS, "כתיבה שאושרה ואבדה")
    assert has(report, SKIP, "כתיבה שאושרה ואבדה (בדיקה 4)")
    assert list(scratch.iterdir()) == []  # the folder was still checked and removed


def test_the_write_loop_lasts_as_long_as_asked_even_when_calls_block(scratch, monkeypatch):
    real = probe.attempt

    def attempt(fn, timeout=30.0):
        out = real(fn, timeout)
        # every write of the loop (the call with the 75 s limit) is reported to have hung for a while, like a server
        # that does not answer: no real waiting, so no timing to depend on
        return winfile.Outcome(out.code, out.value, 1.6) if timeout == 75 else out

    monkeypatch.setattr(probe, "attempt", attempt)
    monkeypatch.setattr(probe, "STALL", 1.0)
    report = report_of(scratch=scratch, suites=(4,), seconds=3, recheck=())  # `seconds` is a time, not a number of attempts
    assert has(report, INFO, "הלולאה קוצרה") and "ניסיונות שבוצעו: 2 מתוך 3" in report
    assert has(report, PASS, "קבצים שאושרו וגם נמצאו בתיקייה")  # blocked for >= STALL, nothing lost, the loop ran to its end
    assert "החסימה הארוכה ביותר: 1.600 שניות" in report


def test_the_write_loop_makes_every_attempt_even_when_the_wall_clock_runs_slow(scratch, monkeypatch):
    jumps = itertools.count()  # a wall clock that jumps a second at every look: the guard must not be measured with it
    monkeypatch.setattr(probe, "time", types.SimpleNamespace(perf_counter=lambda: float(next(jumps)), sleep=time.sleep))
    report = report_of(scratch=scratch, suites=(4,), seconds=6, recheck=())
    assert "ניסיונות: 6, אושרו: 6, נכשלו: 0" in report and not has(report, INFO, "הלולאה קוצרה")


class QuickEvent(threading.Event):
    """A cancel flag whose waits do not wait: a run that would sleep for minutes finishes at once."""

    def wait(self, timeout=None) -> bool:
        return self.is_set()


def lose_after_confirming(monkeypatch, damage):
    """Every call is confirmed, then `damage(path)` happens to some of the files (a server that drops what it said it saved)."""
    real = probe._create

    def create(path, data):
        real(path, data)
        damage(path)

    monkeypatch.setattr(probe, "_create", create)


def test_a_confirmed_file_that_is_gone_is_a_failure_even_when_no_cable_was_pulled(scratch, monkeypatch):
    lose_after_confirming(monkeypatch, lambda path: os.remove(path) if path.endswith("w00002.csv") else None)
    report = report_of(scratch=scratch, suites=(4,), seconds=4, recheck=(), cancel=QuickEvent())
    assert has(report, FAIL, "קבצים שאושרו וגם נמצאו בתיקייה") and "(אובדן של כתיבה מאושרת): w00002.csv" in report
    assert has(report, FAIL, "כתיבה שאושרה ואבדה (בדיקה 4)")


def test_a_confirmed_file_that_arrived_short_counts_as_lost(scratch, monkeypatch):
    def shorten(path):
        if path.endswith("w00001.csv"):
            with open(path, "r+b") as handle:
                handle.truncate(10)

    lose_after_confirming(monkeypatch, shorten)
    report = report_of(scratch=scratch, suites=(4,), seconds=3, recheck=(), cancel=QuickEvent())
    assert has(report, FAIL, "קבצים שאושרו וגם נמצאו בתיקייה") and "(אובדן של כתיבה מאושרת): w00001.csv" in report


def test_a_stopped_loop_still_fails_a_lost_confirmed_file(scratch, monkeypatch):
    cancel = QuickEvent()
    lose_after_confirming(monkeypatch, lambda path: os.remove(path) if path.endswith("w00001.csv") else None)
    report = report_of(scratch=scratch, suites=(4,), seconds=60, recheck=(), cancel=cancel,
                       progress=lambda text: cancel.set() if text.startswith("קובץ 3 מתוך") else None)  # fmt: skip
    assert "הריצה הופסקה ידנית לפני סופה" in report and has(report, FAIL, "קבצים שאושרו וגם נמצאו בתיקייה")


def test_the_lost_files_that_are_named_are_the_first_ten(scratch, monkeypatch):
    lose_after_confirming(monkeypatch, os.remove)
    report = report_of(scratch=scratch, suites=(4,), seconds=12, recheck=(), cancel=QuickEvent())
    assert "12 קבצים אושרו ואינם בתיקייה" in report and "w00009.csv" in report and "w00010.csv" not in report


def test_a_write_that_lands_after_the_first_look_is_reported_as_late_and_an_untouched_folder_is_not(scratch, monkeypatch):
    real_create, real_scan, listings = probe._create, os.scandir, []

    def stalled(path, data):
        if os.path.basename(path) == "w00001.csv":
            raise OSError(110, "gone", None, 64)  # failed, and nothing landed yet
        real_create(path, data)

    def scan(path):
        if "writeloop-" in str(path):
            listings.append(path)
            if len(listings) == 2:  # the look of the first recheck: the stalled write has completed meanwhile
                real_create(os.path.join(path, "w00001.csv"), probe._payload("late"))
        return real_scan(path)

    monkeypatch.setattr(probe, "_create", stalled)
    monkeypatch.setattr(os, "scandir", scan)
    report = report_of(scratch=scratch, suites=(4,), seconds=3, recheck=(0, 0), cancel=QuickEvent())
    assert "קובץ אחד השתנה מאז הבדיקה הראשונה (כתיבה שהסתיימה באיחור)" in report
    assert report.count("0 קבצים השתנו מאז הבדיקה הראשונה") == 1 and report.count("באיחור") == 1


def test_the_rechecks_wait_for_their_delays_counted_from_the_end_of_the_loop(scratch):
    class Waits(QuickEvent):
        def __init__(self):
            super().__init__()
            self.timeouts = []

        def wait(self, timeout=None) -> bool:
            self.timeouts.append(timeout)
            return super().wait(timeout)

    waits = Waits()
    report_of(scratch=scratch, suites=(4,), seconds=2, recheck=(1, 3), cancel=waits)
    assert waits.timeouts[-2:] == [1, 2]  # one second, then two more (not three)


def test_the_rechecks_are_done_in_ascending_order_whatever_order_they_were_given_in(scratch):
    report = report_of(scratch=scratch, suites=(4,), seconds=2, recheck=(3, 1), cancel=QuickEvent())
    assert report.count("בדיקה חוזרת אחרי") == 2
    assert report.index("בדיקה חוזרת אחרי 1 שניות") < report.index("בדיקה חוזרת אחרי 3 שניות")


@pytest.fixture
def server_gone_after_the_loop(monkeypatch):
    real = os.scandir

    def scan(path):
        if "writeloop-" in str(path):
            raise OSError(0, "gone", None, 64)
        return real(path)

    monkeypatch.setattr(os, "scandir", scan)


def test_a_write_loop_that_cannot_look_at_the_folder_afterwards_names_the_folder(scratch, server_gone_after_the_loop):
    report = report_of(scratch=scratch, suites=(4,), seconds=2, recheck=(), cancel=QuickEvent())
    assert has(report, FAIL, "בדיקת הקבצים שנכתבו") and "השרת לא היה זמין לבדיקה" in report
    assert "לא נמחקו ונשארו ב-" in report and "writeloop-" in detail_of(report, "בדיקת הקבצים שנכתבו")
    assert has(report, SKIP, "כתיבה שאושרה ואבדה (בדיקה 4)")


def test_a_stop_while_waiting_for_the_server_after_the_loop_is_not_called_a_dead_server(scratch, server_gone_after_the_loop):
    cancel = threading.Event()
    report = report_of(scratch=scratch, suites=(4,), seconds=2, recheck=(), cancel=cancel,
                       progress=lambda text: cancel.set() if "ממתין לחיבור" in text else None)  # fmt: skip
    assert has(report, PARTIAL, "בדיקת הקבצים שנכתבו") and "הריצה הופסקה לפני שהשרת ענה" in report
    assert not has(report, FAIL, "בדיקת הקבצים שנכתבו") and "writeloop-" in detail_of(report, "בדיקת הקבצים שנכתבו")


# ------------------------------------------------------------------------------------------------ decision and report


@pytest.mark.parametrize(
    ("facts", "status", "words"),
    [
        ({"scan2000": 0.5, "read200_8": 3.0, "p95": 4.0, "lost_confirmed": 0}, PASS, ""),
        ({"scan2000": 1.5}, FAIL, "הסף המוצע: 1.000 שניות"),
        ({"read200_8": 12.0}, FAIL, "הסף המוצע: 10.0 שניות"),
        ({"p95": 31.0}, FAIL, "הסף המוצע: 30.0 שניות"),
        ({"lost_confirmed": 1}, FAIL, "קובץ אחד"),
        ({"lost_confirmed": 3}, FAIL, "3 קבצים"),
        ({"lost_rounds": 1}, FAIL, "אינו נמדד כשיש סבב שלא נענה"),
    ],
)  # fmt: skip
def test_the_limits_are_proposals_that_decide_pass_or_fail(facts, status, words):
    run = probe.Run(None, None)
    run.facts.update(facts)
    probe._decide(run, (2, 3, 4))
    statuses = {c.status for c in run.checks if c.title != "הערה" and c.status != SKIP}
    assert statuses == {status}
    assert words in " ".join(c.detail for c in run.checks)
    note = any(c.title == "הערה" and "הצעה" in c.detail for c in run.checks)
    assert note == any(k in ("scan2000", "read200_8", "p95") for k in facts)


def test_a_suite_that_did_not_run_adds_no_verdict_and_one_that_failed_says_so():
    run = probe.Run(None, None)
    probe._decide(run, (1,))
    assert [(c.status, c.title) for c in run.checks] == [(SKIP, "מבנה ההרשאות של הלוח")]
    other = probe.Run(None, None)
    probe._decide(other, (2,))
    assert [c.status for c in other.checks] == [SKIP, SKIP]
    loop = probe.Run(None, None)
    probe._decide(loop, (4,))  # the write loop ran but never reached a verdict: that is said, not left out
    assert [(c.status, c.title) for c in loop.checks] == [(SKIP, "כתיבה שאושרה ואבדה (בדיקה 4)")]


def test_a_read_back_that_could_not_be_done_never_gives_the_go_for_the_permission_layout():
    run = probe.Run(None, None)
    run.facts.update({"can_create": True, "readback": None, "hardened": True})
    probe._decide(run, (1,))
    assert [c.status for c in run.checks] == [PARTIAL] and "לא הוכרע" in run.checks[0].detail


def test_a_hardening_that_was_not_decided_never_gives_the_go_for_the_permission_layout():
    run = probe.Run(None, None)
    run.facts.update({"can_create": True, "readback": True, "hardened": None})
    probe._decide(run, (1,))
    assert [c.status for c in run.checks] == [PARTIAL]
    assert "ההקשחה לא הוכרעה" in run.checks[0].detail and "מבנה A" not in run.checks[0].detail


@pytest.mark.parametrize("hardened", [True, False, None])
def test_a_failed_sub_folder_or_retry_never_gives_the_go_for_the_permission_layout(hardened):
    run = probe.Run(None, None)
    run.facts.update({"can_create": True, "readback": True, "hardened": hardened, "next_files": False})
    probe._decide(run, (1,))
    assert [c.status for c in run.checks] == [PARTIAL]
    assert run.checks[0].detail.startswith("לא הוכרע: יצירת תיקיית משנה או שליחה חוזרת")
    assert "מבנה A" not in run.checks[0].detail and "הכול עובד" not in run.checks[0].detail


@pytest.mark.parametrize("next_files", [True, None])  # None: the step was never reached (and old facts have no such key)
def test_a_sub_folder_that_worked_or_was_not_tried_leaves_the_decision_to_the_hardening(next_files):
    run = probe.Run(None, None)
    run.facts.update({"can_create": True, "readback": True, "hardened": True, "next_files": next_files})
    probe._decide(run, (1,))
    assert run.checks[0].status == PASS and "מבנה A" in run.checks[0].detail


def test_the_decision_says_that_the_hardening_was_checked_in_the_probe_folder_only():
    run = probe.Run(None, None)
    run.facts.update({"can_create": True, "readback": True, "hardened": True})
    probe._decide(run, (1,))
    assert run.checks[0].status == PASS and "בחשבון זה בלבד" in run.checks[0].detail


def test_the_report_names_what_was_not_tested(board):
    report = report_of(board)
    assert "== מה לא נבדק ==" in report
    for number, name in ((2, "קצב ועומס"), (3, "נראות בין שני מחשבים"), (4, "יומן כתיבה לבדיקת ניתוק")):
        assert f"בדיקה {number} ({name}): לא הורצה." in report  # every suite that was not chosen
    assert "בדיקה 1 (הרשאות ותיקיית הלוח): לא הורצה" not in report
    assert "חשבון עורך שני" in report and "אנטי-וירוס" in report
    assert "בתיקיית log נעשתה קריאה בלבד" in report and "Board-Admins" in report
    assert "Full control" in report and "מנהל דומיין" not in report
    assert "תיקיית ניסוי" not in report  # no scratch folder was used
    assert report.count("\n== ") >= 3 and report.endswith("\n")
    assert "הריצה הופסקה" not in report  # a run that was not stopped carries no stop line


@pytest.mark.parametrize(
    ("suites", "ran", "not_run", "facts", "scope"),
    [((2,), (2,), (1, 3, 4), {}, False),    # no permission suite: nothing about the hardening
     ((3,), (3,), (1, 2, 4), {}, False),
     ((1,), (1,), (2, 3, 4), {"hardened": True}, True),
     ((1,), (1,), (2, 3, 4), {"hardened": None}, True),    # undecided is still a check that ran
     ((1,), (1,), (2, 3, 4), {}, False),    # a viewer, or a folder that cannot be read: it never got that far
     ((1, 2, 3, 4), (1,), (), {"hardened": True}, True),    # stopped after suite 1: its scope is still said
     ((1, 2), (), (3, 4), {}, False)],      # stopped before anything started (2 and 1 were chosen, never started)
)  # fmt: skip
def test_the_not_tested_notes_follow_the_suites_and_the_hardening_scope_only_when_the_check_ran(
        suites, ran, not_run, facts, scope):
    run = probe.Run(None, None)
    run.facts.update(facts)
    report = probe.build_report(run, "board", "scratch", suites, ran, datetime.now())
    tail = report.split("== מה לא נבדק ==")[1]
    for number in (1, 2, 3, 4):
        assert (f"בדיקה {number} ({probe.SUITE_NAMES[number]}): לא הורצה." in tail) == (number in not_run), number
    assert ("בתיקיית log נעשתה קריאה בלבד" in tail) is scope and ("Full control" in tail) is scope
    assert "חשבון עורך שני" in tail and "אנטי-וירוס" in tail  # true of every run


def test_a_real_run_of_one_suite_lists_the_others_as_not_run_and_says_nothing_about_the_hardening(scratch):
    report = report_of(scratch=scratch, suites=(4,), seconds=1, recheck=())
    tail = report.split("== מה לא נבדק ==")[1]
    for number in (1, 2, 3):
        assert f"בדיקה {number} ({probe.SUITE_NAMES[number]}): לא הורצה." in tail
    assert "בדיקה 4" not in tail and "Full control" not in tail and "בתיקיית log נעשתה קריאה בלבד" not in tail


def test_the_hardening_scope_names_full_control_and_not_a_domain_administrator():
    assert "Full control" in probe._HARDENING_SCOPE and "Board-Admins" in probe._HARDENING_SCOPE
    assert "מנהל דומיין" not in probe._HARDENING_SCOPE


def test_a_stop_is_in_the_report_and_the_suites_that_never_started_are_not_listed_as_run(board, scratch):
    cancel = threading.Event()
    report = report_of(board, scratch, (1, 2), cancel=cancel, progress=lambda text: cancel.set())  # stopped at once
    header = next(line for line in report.splitlines() if line.startswith("בדיקות שהורצו"))
    assert header.startswith("בדיקות שהורצו: 1 (") and "2 (" not in header
    assert report.count("הריצה הופסקה ידנית לפני סופה") == 1 and "ושורות 'עבר' מבוססות רק על החלק שהורץ" in report
    assert "בדיקה 2 (קצב ועומס): נבחרה אך לא התחילה, כי הריצה הופסקה" in report
    assert has(report, SKIP, "רשימה חוזרת של 2,000 שמות") and list(scratch.iterdir()) == []


def test_a_mistake_in_one_suite_does_not_lose_the_others(scratch, monkeypatch, crashed_suites):
    def broken(run, folder):
        raise RuntimeError("boom")

    monkeypatch.setattr(probe, "suite_folder", broken)
    report = report_of("x", scratch, (1, 4), seconds=1, recheck=())
    assert has(report, FAIL, "שגיאה פנימית בבדיקה") and "boom" in report and "== בדיקה 4" in report
    assert len(crashed_suites) == 1
    crashed_suites.clear()  # this test expects the crash: the check at the end of every test is satisfied


def test_every_error_kind_has_a_hebrew_sentence():
    assert set(probe._READING) == {*winfile._CODES, winfile.TIMEOUT, winfile.UNKNOWN}
    assert all(re.search("[א-ת]", text) for text in {**probe._READING, **probe._WRITING}.values())


@pytest.mark.parametrize("code", [1295, 112, 39, 1816])
def test_a_full_disk_or_a_used_up_quota_is_not_called_an_unexpected_error(code):
    for writing in (False, True):
        text = probe._failure(code, writing)
        assert "מכסת האחסון" in text and f"קוד Win32 {code}" in text and "בלתי צפויה" not in text


def test_a_denied_write_is_not_called_a_view_only_account_outside_the_dry_run():
    assert "אפשר רק לצפות" not in probe._failure(5, writing=True) and "אפשר רק לצפות" in probe._VIEWER


def test_a_failure_that_has_no_win32_code_does_not_show_one():
    for code in (winfile.TIMED_OUT, winfile.NO_CODE):
        assert "קוד Win32" not in probe._failure(code) and "קוד Win32" not in probe._failure(code, writing=True)


def test_the_probe_creates_a_file_under_a_new_name_only(tmp_path):
    path = str(tmp_path / "a.csv")
    probe._create(path, b"first")
    with pytest.raises(OSError) as caught:
        probe._create(path, b"second")
    assert caught.value.winerror in winfile.FILE_EXISTS and (tmp_path / "a.csv").read_bytes() == b"first"


def test_counts_of_one_are_said_in_the_singular(monkeypatch, tmp_path):
    assert probe._n(1, "פריט אחד", "פריטים") == "פריט אחד" and probe._n(0, "פריט אחד", "פריטים") == "0 פריטים"
    assert probe._n(5, "פריט אחד", "פריטים") == "5 פריטים"
    run = probe.Run(None, None)
    monkeypatch.setattr(probe, "_remove", lambda path: (_ for _ in ()).throw(denied()))
    probe._clean_up(run, [str(tmp_path / "x")], str(tmp_path))
    assert "פריט אחד נשאר" in run.checks[0].detail


# ------------------------------------------------------------------------------------------------ command line


def test_the_command_line_writes_a_utf8_report_with_a_byte_order_mark(board, tmp_path, capsys):
    out = tmp_path / "report.txt"
    code = probe.run_cli(["--probe", str(board), "--out", str(out)])
    raw = out.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf") and b"\r\n" in raw and "דוח בדיקת תיקייה משותפת" in raw.decode("utf-8-sig")
    assert code == 1  # an ordinary folder is not hardened: that check failed
    assert "דוח בדיקת תיקייה משותפת" in capsys.readouterr().out


def test_the_folder_may_be_given_as_probe_equals_folder(board, tmp_path):
    out = tmp_path / "report.txt"
    assert probe.run_cli([f"--probe={board}", "--out", str(out)]) == 1
    assert "דוח בדיקת תיקייה משותפת" in out.read_text(encoding="utf-8-sig")


def test_the_exit_code_is_zero_when_no_check_failed(scratch, tmp_path):
    args = ["--probe", "ignored", "--scratch", str(scratch), "--suites", "4", "--seconds", "2", "--recheck", "", "--out", str(tmp_path / "r.txt")]
    assert probe.run_cli(args) == 0


@pytest.fixture
def no_run(monkeypatch):
    """Fails the test when a usage error is not caught before the run starts."""
    def started(*args, **kwargs):
        raise AssertionError("the run started")

    monkeypatch.setattr(probe, "_execute", started)


@pytest.mark.parametrize(
    "args",
    [[], ["--probe"], ["--probe", "x", "--suites", "9"], ["--probe", "x", "--suites", "a"], ["--probe", "x", "--suites", "2"],
     ["--probe", "x", "--suites", ""], ["--probe", "x", "--role", "Start"], ["--probe", "x", "--seconds", "0"],
     ["--probe", "x", "--seconds", "-3"], ["--probe", "x", "--recheck", "a"]],
)  # fmt: skip
def test_a_wrong_command_line_is_a_usage_error_before_anything_runs(args, no_run, capsys):
    with pytest.raises(SystemExit) as caught:
        probe.run_cli(args)
    assert caught.value.code == 2
    error = capsys.readouterr().err
    assert "שגיאה בשורת הפקודה" in error and "שימוש: Manager-ist.exe --probe" in error  # Hebrew, with the usage line


def test_an_output_file_that_cannot_be_written_is_found_before_the_run_not_after_it(board, tmp_path, no_run, capsys):
    for out in (tmp_path / "no such folder" / "r.txt", tmp_path):  # a missing folder, and a folder instead of a file
        with pytest.raises(SystemExit) as caught:
            probe.run_cli(["--probe", str(board), "--out", str(out)])
        assert caught.value.code == 2
    assert "לא ניתן לכתוב את קובץ הפלט" in capsys.readouterr().err
    assert not (tmp_path / "no such folder").exists()


def test_a_usage_error_leaves_no_output_file_behind(board, tmp_path, no_run):
    out = tmp_path / "r.txt"
    with pytest.raises(SystemExit):
        probe.run_cli(["--probe", str(board), "--suites", "9", "--out", str(out)])
    assert not out.exists()


def test_the_report_reaches_the_console_before_the_file_is_written(board, tmp_path, monkeypatch, capsys):
    real_open, order = open, []

    def noting_open(path, mode="r", *args, **kwargs):
        if str(path).endswith("r.txt") and mode == "w":
            order.append(capsys.readouterr().out)  # what the console had received before the file was opened
        return real_open(path, mode, *args, **kwargs)

    monkeypatch.setitem(probe.__dict__, "open", noting_open)
    probe.run_cli(["--probe", str(board), "--out", str(tmp_path / "r.txt")])
    assert "דוח בדיקת תיקייה משותפת" in order[0]


def test_a_report_file_that_cannot_be_written_after_the_run_is_exit_code_3_and_the_report_is_on_the_console(
    board, tmp_path, monkeypatch, capsys
):
    real_open = open

    def failing_open(path, mode="r", *args, **kwargs):
        if str(path).endswith("r.txt") and mode == "w":  # the pre-check (mode "a") passed: the file became unwritable
            raise PermissionError(13, "locked", str(path))
        return real_open(path, mode, *args, **kwargs)

    monkeypatch.setitem(probe.__dict__, "open", failing_open)
    assert probe.run_cli(["--probe", str(board), "--out", str(tmp_path / "r.txt")]) == 3  # not 1: no check is meant by it
    seen = capsys.readouterr()
    assert "דוח בדיקת תיקייה משותפת" in seen.out and "לא ניתן לכתוב את קובץ הפלט" in seen.err
    assert "Traceback" not in seen.err


def test_a_pipe_under_a_code_page_without_hebrew_still_gets_the_report_and_the_file(board, tmp_path, monkeypatch):
    streams = [io.TextIOWrapper(io.BytesIO(), encoding="cp1252") for _ in range(2)]  # what a pipe may default to
    monkeypatch.setattr(sys, "stdout", streams[0])
    monkeypatch.setattr(sys, "stderr", streams[1])
    out = tmp_path / "report.txt"
    probe.run_cli(["--probe", str(board), "--out", str(out)])
    streams[0].flush()
    assert "דוח בדיקת תיקייה משותפת" in streams[0].buffer.getvalue().decode("utf-8")
    assert "דוח בדיקת תיקייה משותפת" in out.read_text(encoding="utf-8-sig")  # the pre-created file is not left empty


def test_ctrl_c_in_a_command_line_run_is_the_stop_button_and_the_report_is_still_written(board, tmp_path, monkeypatch):
    original = signal.getsignal(signal.SIGINT)

    def say(self, text):  # the first progress line: "the user presses Ctrl+C" (the installed handler is called, as
        handler = signal.getsignal(signal.SIGINT)  # Windows would; a lost handler would end the test, not the session)
        if handler is not original:
            handler(signal.SIGINT, None)

    monkeypatch.setattr(probe.Run, "say", say)
    out = tmp_path / "r.txt"
    try:
        probe.run_cli(["--probe", str(board), "--out", str(out)])
    finally:
        signal.signal(signal.SIGINT, original)  # (whatever the test found)
    text = out.read_text(encoding="utf-8-sig")
    assert "הריצה הופסקה ידנית לפני סופה" in text and list(board.iterdir()) == []


def test_the_handler_of_ctrl_c_is_the_old_one_again_after_the_run_even_when_it_crashes(board, monkeypatch):
    original, during = signal.getsignal(signal.SIGINT), []

    def crash(*args):
        during.append(signal.getsignal(signal.SIGINT))
        raise RuntimeError("boom")

    monkeypatch.setattr(probe, "_execute", crash)
    try:
        with pytest.raises(RuntimeError):
            probe.run_cli(["--probe", str(board)])
        assert signal.getsignal(signal.SIGINT) is original and during[0] is not original
    finally:
        signal.signal(signal.SIGINT, original)


def test_a_windowed_run_without_an_output_file_keeps_the_report_in_the_app_folder(board, app_data, monkeypatch):
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    probe.run_cli(["--probe", str(board)])
    (saved,) = (app_data / "Manager-ist").glob("probe-report-*.txt")
    assert "דוח בדיקת תיקייה משותפת" in saved.read_text(encoding="utf-8-sig")


def test_a_windowed_run_with_a_wrong_command_line_exits_with_2_and_prints_nothing(monkeypatch):
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    with pytest.raises(SystemExit) as caught:
        probe.run_cli(["--probe", "x", "--suites", "9"])
    assert caught.value.code == 2


def test_the_self_test_check_of_the_probe_passes_and_leaves_nothing(tmp_path):
    from manager_ist import selftest

    assert "cleaned up" in selftest._check_probe({"tmp": tmp_path})
    assert list((tmp_path / "probe-target").iterdir()) == []
