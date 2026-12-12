"""Excel export, workbook refresh, template and import rules (manager_ist/excel.py). No Qt."""

from __future__ import annotations

import ast
import os
import re
import subprocess
import sys
import zipfile
from datetime import date, datetime
from pathlib import Path

import pytest
from openpyxl import DEFUSEDXML, Workbook, load_workbook

from manager_ist import excel, logic
from manager_ist.repo import UserError
from manager_ist.workspace import create_workspace

ROOT = Path(__file__).resolve().parent.parent
TODAY = date(2026, 12, 10)
HEADERS = [header for _, header in excel.IMPORT_FIELDS]
MAPPING = excel.auto_map(HEADERS)  # every import field maps to its own column
HEBREW = re.compile("[א-ת]")


def line(**fields) -> list:
    """One file row in the order of the import columns."""
    unknown = set(fields) - set(MAPPING)
    assert not unknown, unknown
    return [fields.get(key) for key, _ in excel.IMPORT_FIELDS]


def check(repo, *rows, project_name=None):
    return excel.validate_rows(repo, MAPPING, list(rows), project_name)


def make_book(path: Path, sheets: dict[str, list[list]]) -> Path:
    book = Workbook()
    book.remove(book.active)
    for name, rows in sheets.items():
        sheet = book.create_sheet(name)
        for row in rows:
            sheet.append(row)
    book.save(path)
    return path


def add_task(repo, title="משימה", participants=(), steps=(), **fields) -> int:
    return repo.save_task({"title": title, **fields}, list(participants), list(steps))


def tasks(repo):
    return repo.all_tasks(TODAY)


def status_id(repo, kind: str) -> int:
    return next(s["id"] for s in repo.list_items("status") if s["kind"] == kind)


@pytest.fixture
def seeded(ws):
    """A workspace with people, a subject with a subtopic, a project and three tasks (one archived)."""
    repo = ws.repo
    ids = {
        "subject": repo.add_item("subject", "אופטיקה"),
        "project": repo.add_item("project", "פרויקט אורון", folder="D:\\Oron"),
        "dana": repo.add_person("דנה אלון"),
        "yoav": repo.add_person("יואב ברק"),
        "gil": repo.add_person("גיל שחר"),
    }
    ids["subtopic"] = repo.add_subtopic(ids["subject"], "יישור קרן")
    ids["t1"] = add_task(
        repo,
        "יישור קרן בשולחן",
        description="תיאור\nבשתי שורות",
        notes="הערה",
        folder="D:\\Oron\\t1",
        subject_id=ids["subject"],
        subtopic_id=ids["subtopic"],
        project_id=ids["project"],
        responsible_id=ids["dana"],
        issuer_id=ids["yoav"],
        enterer_id=ids["gil"],
        priority_id=repo.list_items("priority")[0]["id"],
        received_date="2026-11-01",
        start_date="2026-11-02",
        current_due="2026-12-05",
        participants=[ids["yoav"]],
        steps=[
            {"title": "הכנה", "done": True},
            {"title": "13 בקרת פרויקט", "kind": "folder", "ref": "engineering_project/13"},
            {"title": "ביצוע", "done": False},
        ],
    )
    ids["t2"] = add_task(repo, "כיול מד הספק", responsible_id=ids["yoav"], current_due="2026-12-31")
    ids["t3"] = add_task(repo, "משימה ישנה")
    repo.set_task_archived(ids["t3"], True)
    return ws, ids


def export_all(repo, rows=None):
    return excel.export_rows(repo, rows if rows is not None else tasks(repo))


# ------------------------------------------------------------------------------------------------ export


def test_export_layout(seeded, tmp_path):
    ws, _ = seeded
    path = tmp_path / "out.xlsx"
    excel.write_tasks_workbook(path, export_all(ws.repo))
    book = load_workbook(path)
    assert book.sheetnames == ["משימות", "סיכום"]
    sheet = book["משימות"]
    assert sheet.sheet_view.rightToLeft and book["סיכום"].sheet_view.rightToLeft
    assert [c.value for c in sheet[1]] == [header for _, header in excel.TASK_COLUMNS]
    assert len(excel.TASK_COLUMNS) == 24
    assert all(c.font.bold and c.fill.fgColor.rgb not in (None, "00000000") for c in sheet[1])
    assert sheet.freeze_panes == "A2"
    assert sheet.auto_filter.ref == f"A1:X{1 + 3}"
    assert sheet.column_dimensions["B"].width > sheet.column_dimensions["A"].width  # title is wider than the number


def test_the_organisation_columns_are_not_exported_or_imported(seeded, tmp_path):
    ws, _ = seeded
    removed = {"branch": "ענף", "department": "מחלקה", "group": "קבוצה"}
    assert not set(removed) & {key for key, _ in excel.TASK_COLUMNS}
    assert not set(removed.values()) & {header for _, header in excel.TASK_COLUMNS}
    assert not set(removed) & {key for key, _ in excel.IMPORT_FIELDS}
    assert not set(removed) & set(export_all(ws.repo)[0])
    path = tmp_path / "out.xlsx"
    excel.write_tasks_workbook(path, export_all(ws.repo))
    assert not set(removed.values()) & {c.value for c in load_workbook(path)["משימות"][1]}


def test_an_old_file_with_organisation_columns_still_imports_and_ignores_them(ws, tmp_path):
    path = make_book(
        tmp_path / "old.xlsx",
        {
            "משימות": [
                ["שם המשימה", "ענף", "מחלקה", "קבוצה", "סטטוס"],
                ["משימה מקובץ ישן", "ענף א", "מחלקה א", "קבוצה א", "בתהליך"],
            ]
        },
    )
    headers, rows = excel.read_workbook(path)["משימות"]
    mapping = excel.auto_map(headers)
    assert [k for k, v in mapping.items() if v in (1, 2, 3)] == []  # the three columns are not mapped
    [result] = excel.validate_rows(ws.repo, mapping, rows)
    assert result.status == "ok" and result.messages == [] and result.creates == []
    summary = excel.commit_import(ws.repo, [result])
    assert summary.created_tasks == 1 and summary.created_lookups == {}
    assert [(t.title, t.status_name) for t in tasks(ws.repo)] == [("משימה מקובץ ישן", "בתהליך")]


def test_export_cells_are_typed(seeded, tmp_path):
    ws, ids = seeded
    path = tmp_path / "out.xlsx"
    excel.write_tasks_workbook(path, export_all(ws.repo))
    sheet = load_workbook(path)["משימות"]
    col = {c.value: c.column for c in sheet[1]}

    def cell(header, row=2):
        return sheet.cell(row, col[header])

    assert cell("מספר משימה").value == ids["t1"] and cell("מספר משימה").data_type == "n"
    assert cell("שם המשימה").value == "יישור קרן בשולחן"
    assert cell("תיאור").value == "תיאור\nבשתי שורות"
    assert cell("אחראי משימה").value == "דנה אלון" and cell("נותן המשימה").value == "יואב ברק"
    assert cell("מזין המשימה").value == "גיל שחר" and cell("מזין המשימה", 3).value is None
    assert cell("משתתפים נוספים").value == "יואב ברק"
    assert cell("תת־נושא").value == "יישור קרן"
    assert cell("שלבי ביצוע").value == "✓ הכנה\nביצוע"  # (the cross-cutting folder of t1 is not a step)
    assert cell("התקדמות").value == 0.5 and cell("התקדמות").number_format == "0%"
    for header, expected in (("תאריך קבלה", date(2026, 11, 1)), ("מועד יעד נוכחי", date(2026, 12, 5))):
        assert cell(header).is_date and cell(header).number_format == "dd/mm/yyyy"
        assert cell(header).value == datetime(expected.year, expected.month, expected.day)
    assert cell("תאריך השלמה").value is None
    assert cell("בארכיון").value is None and cell("בארכיון", 4).value == "כן"  # the archived task is marked


def steps_and_participants_by_get_task(repo, rows) -> list[tuple[str, str]]:
    """The two cells export_rows used to build by asking for every task on its own (four queries each)."""
    people = {p["id"]: p["name"] for p in repo.list_people(include_archived=True)}
    cells = []
    for r in rows:
        task = repo.get_task(r.id)
        work = [s for s in task["steps"] if s["kind"] == "step"]
        steps = "\n".join((f"{excel.DONE_MARK} " if s["done"] else "") + s["title"] for s in work)
        cells.append(("; ".join(people[i] for i in task["participants"]), steps))
    return cells


def test_export_steps_and_participants_are_what_get_task_gives(ws):
    repo = ws.repo
    a, b, c, d = (repo.add_person(name) for name in ("אבי", "בני", "גלית", "דנה"))
    add_task(repo, "ללא שלבים וללא משתתפים")
    add_task(
        repo, "הכול", responsible_id=a, participants=[d, b, c],
        steps=[{"title": "ראשון", "done": True}, {"title": "13 בקרה", "kind": "folder", "ref": "x/13"},
               {"title": "שני"}, {"title": "שלישי", "done": True}],
    )  # fmt: skip
    only_folders = add_task(repo, "תיקיות בלבד", participants=[a], steps=[{"title": "תיקייה", "kind": "folder"}])
    reordered = add_task(repo, "סדר חדש", steps=[{"title": "א"}, {"title": "ב"}, {"title": "ג", "done": True}])
    repo.save_task(
        {"id": reordered, "title": "סדר חדש"}, [], [{"title": "ג", "done": True}, {"title": "א"}, {"title": "ב"}]
    )
    archived = add_task(repo, "בארכיון", participants=[c], steps=[{"title": "שלב", "done": True}])
    repo.set_task_archived(archived, True)
    repo.set_person_archived(d, True)  # an archived participant is still named
    with repo.conn:  # steps with the same position keep the order of their numbers
        repo.conn.executemany(
            "INSERT INTO task_step (task_id, position, title, done) VALUES (?, ?, ?, ?)",
            [(only_folders, 5, "ב", 1), (only_folders, 2, "ג", 0), (only_folders, 2, "ד", 0)],
        )
    rows = tasks(repo)
    exported = export_all(repo, rows)
    expected = steps_and_participants_by_get_task(repo, rows)
    assert [(r["participants"], r["steps"]) for r in exported] == expected
    assert exported[1]["steps"] == f"{excel.DONE_MARK} ראשון\nשני\n{excel.DONE_MARK} שלישי"  # the folder is no step
    assert exported[1]["participants"] == "בני; גלית; דנה"
    assert exported[3]["steps"] == f"{excel.DONE_MARK} ג\nא\nב"
    assert exported[0]["steps"] == exported[0]["participants"] == ""
    subset = [rows[3], rows[1]]  # a filtered export lists its rows in the order given
    assert [(r["participants"], r["steps"]) for r in export_all(repo, subset)] == [expected[3], expected[1]]
    assert export_all(repo, []) == []


def test_export_asks_the_database_a_fixed_number_of_times_not_once_per_task(ws):
    repo = ws.repo
    person = repo.add_person("דנה")
    for number in range(40):
        add_task(repo, f"משימה {number}", participants=[person], steps=[{"title": "שלב"}, {"title": "עוד"}])
    statements: list[str] = []
    ws.conn.set_trace_callback(statements.append)
    export_all(repo)
    few = len(statements)
    statements.clear()
    export_all(repo, tasks(repo)[:3])
    ws.conn.set_trace_callback(None)
    assert few == len(statements) and few <= 5  # the people list and the two bulk reads, whatever the task count


def test_export_deadline_state_is_a_label(seeded):
    ws, _ = seeded
    rows = export_all(ws.repo)
    assert {r["deadline"] for r in rows} <= set(excel.DEADLINE_STATE_LABELS.values())
    assert rows[0]["deadline"] == logic.DEADLINE_LABELS["overdue"]


def test_summary_sheet_counts_active_tasks(seeded, tmp_path):
    ws, _ = seeded
    path = tmp_path / "out.xlsx"
    excel.write_tasks_workbook(path, export_all(ws.repo))
    sheet = load_workbook(path)["סיכום"]
    cells = {sheet.cell(r, 1).value: sheet.cell(r, 2).value for r in range(1, sheet.max_row + 1)}
    assert cells["משימות פעילות"] == 2 and cells["משימות בארכיון"] == 1
    assert cells["טרם החל"] == 2  # by status (archived task not counted)
    assert cells["באיחור"] == 1 and cells["במסגרת הזמן"] == 1 and cells["ללא מועד יעד"] == 0


def test_empty_export_is_still_a_valid_workbook(ws, tmp_path):
    path = tmp_path / "empty.xlsx"
    excel.write_tasks_workbook(path, [])
    book = load_workbook(path)
    assert book.sheetnames == ["משימות", "סיכום"]
    assert book["משימות"].max_row == 1


EVIL = ["=1+1", "+cmd|' /C calc'!A0", "-2+3", "@SUM(A1)", '=HYPERLINK("http://x","y")']


def test_text_that_looks_like_a_formula_stays_text(ws, tmp_path):
    repo = ws.repo
    person = repo.add_person("=SUM(1)")
    for i, evil in enumerate(EVIL):
        add_task(
            repo,
            evil,
            description=evil,
            notes=evil,
            folder=evil,
            responsible_id=person,
            steps=[{"title": evil, "done": False}],
        )
    path = tmp_path / "evil.xlsx"
    excel.write_tasks_workbook(path, export_all(repo))
    with zipfile.ZipFile(path) as archive:
        assert b"<f>" not in archive.read("xl/worksheets/sheet1.xml")
    sheet = load_workbook(path)["משימות"]
    col = {c.value: c.column for c in sheet[1]}
    for row, evil in enumerate(EVIL, start=2):
        for header in ("שם המשימה", "תיאור", "הערות", "תיקייה"):
            cell = sheet.cell(row, col[header])
            assert (cell.value, cell.data_type) == (evil, "s")
        assert sheet.cell(row, col["אחראי משימה"]).value == "=SUM(1)"
        assert sheet.cell(row, col["שלבי ביצוע"]).value == evil
    # and they come back unchanged through the importer
    headers, rows = excel.read_workbook(path)["משימות"]
    assert [r[col["שם המשימה"] - 1] for r in rows] == EVIL


def test_control_characters_and_huge_text_do_not_break_the_file(ws, tmp_path):
    add_task(ws.repo, "כותרת\x00עם\x07תווים", description="א" * (excel.MAX_CELL_CHARS + 500))
    path = tmp_path / "odd.xlsx"
    excel.write_tasks_workbook(path, export_all(ws.repo))
    _, rows = excel.read_workbook(path)["משימות"]
    assert rows[0][1] == "כותרתעםתווים"
    assert len(rows[0][2]) == excel.MAX_CELL_CHARS


def test_write_to_a_missing_folder_is_a_hebrew_error(tmp_path):
    with pytest.raises(UserError) as caught:
        excel.write_tasks_workbook(tmp_path / "nope" / "x.xlsx", [])
    assert HEBREW.search(str(caught.value)) and not isinstance(caught.value, excel.WorkbookLocked)
    assert list(tmp_path.glob("**/*.partial")) == []


# ------------------------------------------------------------------------------------------------ refresh


def test_refresh_creates_the_workbook_and_records_the_state(seeded):
    ws, _ = seeded
    assert ws.prefs["workbook"]["stale"] is True and not ws.workbook_path.exists()
    excel.refresh_workbook(ws, export_all(ws.repo))
    state = ws.prefs["workbook"]
    assert ws.workbook_path.is_file() and state["stale"] is False and state["signature"]
    assert state["refreshed_at"].startswith("20")
    assert load_workbook(ws.workbook_path)["משימות"].max_row == 4
    assert '"stale": false' in (ws.folder / "workspace.json").read_text(encoding="utf-8")


def test_refresh_again_when_nobody_touched_the_file(seeded):
    ws, _ = seeded
    excel.refresh_workbook(ws, export_all(ws.repo))
    add_task(ws.repo, "חדשה")
    excel.refresh_workbook(ws, export_all(ws.repo))
    assert load_workbook(ws.workbook_path)["משימות"].max_row == 5


def test_refresh_refuses_a_file_changed_outside(seeded):
    ws, _ = seeded
    excel.refresh_workbook(ws, export_all(ws.repo))
    make_book(ws.workbook_path, {"משימות": [["שם המשימה"], ["נוסף ידנית ב־Excel"]]})  # someone edits the file
    before = ws.workbook_path.read_bytes()
    state = dict(ws.prefs["workbook"])
    with pytest.raises(excel.WorkbookModifiedExternally):
        excel.refresh_workbook(ws, export_all(ws.repo))
    assert ws.workbook_path.read_bytes() == before and ws.prefs["workbook"] == state  # nothing happened
    excel.refresh_workbook(ws, export_all(ws.repo), overwrite=True)  # only after an explicit decision
    assert load_workbook(ws.workbook_path)["משימות"].max_row == 4
    excel.refresh_workbook(ws, export_all(ws.repo))  # and from then on it is ours again


def test_refresh_notices_a_changed_modification_time(seeded):
    ws, _ = seeded
    excel.refresh_workbook(ws, export_all(ws.repo))
    stat = ws.workbook_path.stat()
    os.utime(ws.workbook_path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 5_000_000_000))
    with pytest.raises(excel.WorkbookModifiedExternally):
        excel.refresh_workbook(ws, export_all(ws.repo))


def test_refresh_never_overwrites_a_file_it_did_not_write(seeded):
    ws, _ = seeded
    make_book(ws.workbook_path, {"גיליון": [["x"]]})  # a workbook of the same name that we have never written
    with pytest.raises(excel.WorkbookModifiedExternally):
        excel.refresh_workbook(ws, export_all(ws.repo))
    assert load_workbook(ws.workbook_path).sheetnames == ["גיליון"]


def test_locked_workbook_keeps_the_database_and_the_old_file(seeded, monkeypatch):
    ws, _ = seeded
    excel.refresh_workbook(ws, export_all(ws.repo))
    old = ws.workbook_path.read_bytes()
    add_task(ws.repo, "נשמרה למרות הנעילה")
    ws.mark_workbook_stale()  # what AppContext does after every write
    state = dict(ws.prefs["workbook"])

    def locked(src, dst):
        raise PermissionError(13, "The process cannot access the file", dst)

    monkeypatch.setattr(os, "replace", locked)
    with pytest.raises(excel.WorkbookLocked) as caught:
        excel.refresh_workbook(ws, export_all(ws.repo))
    monkeypatch.undo()

    assert HEBREW.search(str(caught.value))
    assert ws.workbook_path.read_bytes() == old  # the file was not touched ...
    assert list(ws.folder.glob("*.partial")) == []  # ... and no half-written leftovers
    assert [t.title for t in tasks(ws.repo)][-1] == "נשמרה למרות הנעילה"  # the database kept the change
    assert ws.prefs["workbook"]["stale"] is True and ws.prefs["workbook"]["signature"] == state["signature"]
    excel.refresh_workbook(ws, export_all(ws.repo))  # closing Excel and trying again works
    assert ws.prefs["workbook"]["stale"] is False


def test_export_to_a_locked_file_raises_workbook_locked(tmp_path, monkeypatch):
    target = tmp_path / "x.xlsx"
    monkeypatch.setattr(os, "replace", lambda *_: (_ for _ in ()).throw(PermissionError()))
    with pytest.raises(excel.WorkbookLocked):
        excel.write_tasks_workbook(target, [])
    assert list(tmp_path.glob("x.xlsx*")) == []


# ------------------------------------------------------------------------------------------------ reading


def test_read_workbook_headers_rows_and_numbering(tmp_path):
    path = make_book(
        tmp_path / "a.xlsx",
        {
            "משימות": [
                ["  שם המשימה  ", "תיאור", None, "  "],
                ["א", "ב"],
                [None, None],  # row 3 is empty: it keeps its place
                ["ג", 5, None, None],
                ["   ", None],  # whitespace only, and last: dropped
            ],
            "ריק": [],
        },
    )
    sheets = excel.read_workbook(path)
    assert list(sheets) == ["משימות", "ריק"]
    headers, rows = sheets["משימות"]
    assert headers == ["שם המשימה", "תיאור"]
    assert rows == [["א", "ב"], [], ["ג", 5]]  # rows[i] is row i + 2
    assert sheets["ריק"] == ([], [])


def test_read_workbook_keeps_row_numbers_when_rows_are_missing(tmp_path):
    path = tmp_path / "gaps.xlsx"
    book = Workbook()
    sheet = book.active
    sheet.title = "משימות"
    sheet["A1"] = "שם המשימה"
    sheet["A4"] = "בשורה ארבע"
    sheet["A9"] = "בשורה תשע"
    book.save(path)
    _, rows = excel.read_workbook(path)["משימות"]
    assert rows[2][0] == "בשורה ארבע" and rows[7][0] == "בשורה תשע" and len(rows) == 8


def test_read_workbook_returns_values_and_never_evaluates_formulas(tmp_path):
    path = tmp_path / "f.xlsx"
    book = Workbook()
    sheet = book.active
    sheet.append(["כותרת", "תאריך", "מספר"])
    sheet.append(["=1+1", datetime(2026, 12, 31), 3.0])  # a real formula, written by Excel semantics
    book.save(path)
    _, rows = excel.read_workbook(path)[book.active.title]
    assert rows == [[None, datetime(2026, 12, 31), 3.0]]  # no cached result: nothing is computed here


def test_read_workbook_accepts_exactly_the_row_limit_and_refuses_one_more(tmp_path):
    def write(n):
        book = Workbook(write_only=True)
        sheet = book.create_sheet("משימות")
        sheet.append(["שם המשימה"])
        for i in range(n):
            sheet.append([f"משימה {i}"])
        path = tmp_path / f"{n}.xlsx"
        book.save(path)
        return path

    _, rows = excel.read_workbook(write(excel.MAX_ROWS))["משימות"]
    assert len(rows) == excel.MAX_ROWS
    with pytest.raises(UserError) as caught:
        excel.read_workbook(write(excel.MAX_ROWS + 1))
    assert "50,000" in str(caught.value) and HEBREW.search(str(caught.value))


def test_read_workbook_refuses_big_files(tmp_path, monkeypatch):
    path = make_book(tmp_path / "a.xlsx", {"משימות": [["שם המשימה"], ["x"]]})
    monkeypatch.setattr(excel, "MAX_FILE_BYTES", 100)
    with pytest.raises(UserError, match="גדול מדי"):
        excel.read_workbook(path)
    monkeypatch.undo()
    monkeypatch.setattr(excel, "MAX_UNPACKED_BYTES", 100)
    with pytest.raises(UserError, match="גדול מדי"):
        excel.read_workbook(path)


def test_read_workbook_turns_every_bad_file_into_a_hebrew_message(tmp_path):
    notxlsx = tmp_path / "text.xlsx"
    notxlsx.write_text("זה לא קובץ Excel", encoding="utf-8")
    empty = tmp_path / "empty.xlsx"
    empty.write_bytes(b"")
    old_xls = tmp_path / "old.xls"
    old_xls.write_bytes(bytes.fromhex("D0CF11E0A1B11AE1") + b"\0" * 600)
    wrong_zip = tmp_path / "zip.xlsx"
    with zipfile.ZipFile(wrong_zip, "w") as archive:
        archive.writestr("hello.txt", "hello")
    truncated = make_book(tmp_path / "t.xlsx", {"משימות": [["שם המשימה"]]})
    truncated.write_bytes(truncated.read_bytes()[:200])
    for path in (notxlsx, empty, old_xls, wrong_zip, truncated):
        with pytest.raises(UserError) as caught:
            excel.read_workbook(path)
        assert HEBREW.search(str(caught.value)) and "Traceback" not in str(caught.value), path.name
    with pytest.raises(UserError, match="לא נמצא"):
        excel.read_workbook(tmp_path / "missing.xlsx")
    with pytest.raises(UserError):
        excel.read_workbook(tmp_path)  # a folder


def test_read_workbook_explains_a_file_that_another_program_holds(tmp_path, monkeypatch):
    path = make_book(tmp_path / "a.xlsx", {"משימות": [["שם המשימה"]]})

    def denied(*_args, **_kwargs):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr("openpyxl.load_workbook", denied)  # read_workbook imports it when it runs
    with pytest.raises(UserError, match="הרשאה"):
        excel.read_workbook(path)


def test_read_workbook_does_not_expand_xml_entities(tmp_path):
    assert DEFUSEDXML  # openpyxl parses with defusedxml
    good = make_book(tmp_path / "good.xlsx", {"משימות": [["שם המשימה"], ["x"]]})
    bomb = (
        '<?xml version="1.0"?><!DOCTYPE bomb [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;">]>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
        '<row r="1"><c r="A1" t="inlineStr"><is><t>&b;</t></is></c></row></sheetData></worksheet>'
    )
    evil = tmp_path / "evil.xlsx"
    with zipfile.ZipFile(good) as src, zipfile.ZipFile(evil, "w") as dst:
        for item in src.infolist():
            data = bomb.encode() if item.filename == "xl/worksheets/sheet1.xml" else src.read(item.filename)
            dst.writestr(item.filename, data)
    with pytest.raises(UserError) as caught:
        excel.read_workbook(evil)
    assert HEBREW.search(str(caught.value))


# ------------------------------------------------------------------------------------------------ column mapping


def test_auto_map_matches_our_headers_in_any_order_with_extras_and_gaps():
    headers = ["הערות", "משהו אחר", "שם המשימה", "  סטטוס ", "מועד יעד נוכחי", "אחראי משימה"]
    mapping = excel.auto_map(headers)
    assert mapping["notes"] == 0 and mapping["title"] == 2 and mapping["status"] == 3
    assert mapping["current_due"] == 4 and mapping["responsible"] == 5
    assert mapping["description"] is None and mapping["folder"] is None
    assert set(mapping) == {key for key, _ in excel.IMPORT_FIELDS}


def test_auto_map_ignores_the_columns_the_application_computes():
    mapping = excel.auto_map(["מספר משימה", "התקדמות", "מצב מועד יעד", "בארכיון"])
    assert all(index is None for index in mapping.values())


def test_auto_map_normalises_but_does_not_guess():
    mapping = excel.auto_map(["תת-נושא", "שם  המשימה", "הערות", "שם משימה", "תאריך התחלה", "תאריך התחלה"])
    assert mapping["subtopic"] == 0  # a plain hyphen instead of the Hebrew maqaf
    assert mapping["title"] == 1  # double space
    assert mapping["start"] == 4  # a repeated header: the first column wins
    assert mapping["description"] is None  # "שם משימה" without ה is not "שם המשימה", and nothing is guessed
    assert excel.auto_map([]) == dict.fromkeys(MAPPING)


def test_auto_map_ignores_invisible_direction_marks_added_by_other_programs():
    mapping = excel.auto_map(["\u200fשם המשימה\u200f", "\u2067סטטוס\u2069"])
    assert mapping["title"] == 0 and mapping["status"] == 1


def test_auto_map_of_our_own_export_covers_every_import_field(seeded, tmp_path):
    ws, _ = seeded
    path = tmp_path / "e.xlsx"
    excel.write_tasks_workbook(path, export_all(ws.repo))
    headers, _ = excel.read_workbook(path)["משימות"]
    mapping = excel.auto_map(headers)
    assert [k for k, v in mapping.items() if v is None] == []


# ------------------------------------------------------------------------------------------------ validation


def test_a_valid_row_has_no_messages(ws):
    [result] = check(ws.repo, line(title="משימה תקינה", status="בתהליך", priority="גבוה"))
    assert (result.status, result.messages, result.creates, result.row) == ("ok", [], [], 2)
    assert result.values["title"] == "משימה תקינה"


def test_title_is_required(ws):
    results = check(ws.repo, line(description="בלי שם"), line(title="   ", notes="x"), line(title=7))
    assert [r.status for r in results] == ["error", "error", "ok"]
    assert results[0].messages == ["שם המשימה חסר"]
    assert results[2].values["title"] == "7"  # a number in the title column is text


def test_dates_accept_excel_iso_and_local_forms_and_refuse_the_rest(ws):
    good = line(
        title="א",
        received=datetime(2026, 1, 2),
        start="2026-01-03",
        original_due="04/01/2026",
        current_due="5.1.2026",
        completed=date(2026, 1, 6),
    )
    [ok] = check(ws.repo, good)
    assert ok.status == "ok"
    assert [ok.values[k] for k in ("received", "start", "original_due", "current_due", "completed")] == [
        "2026-01-02", "2026-01-03", "2026-01-04", "2026-01-05", "2026-01-06",
    ]  # fmt: skip
    bad = check(
        ws.repo,
        line(title="א", start="31/02/2026"),
        line(title="ב", current_due="מחר"),
        line(title="ג", received=45000),  # a bare number is not guessed to be an Excel serial date
        line(title="ד", completed="2026-13-01", original_due="x"),
    )
    assert [r.status for r in bad] == ["error"] * 4
    assert "תאריך התחלה" in bad[0].messages[0] and "31/02/2026" in bad[0].messages[0]
    assert "מועד יעד נוכחי" in bad[1].messages[0]
    assert len(bad[3].messages) == 2  # every problem of a row is listed


def test_unknown_status_and_priority_make_the_row_invalid(ws):
    results = check(
        ws.repo,
        line(title="א", status="בבדיקה"),
        line(title="ב", priority="דחופה מאוד"),
        line(title="ג", status="בתהליך", priority="נמוך"),
    )
    assert [r.status for r in results] == ["error", "error", "ok"]
    assert "בבדיקה" in results[0].messages[0] and "סטטוס" in results[0].messages[0]
    assert "דחופה מאוד" in results[1].messages[0] and "עדיפות" in results[1].messages[0]
    assert results[0].creates == [] and results[1].creates == []  # never created from a row


def test_status_and_priority_names_are_matched_after_normalisation(ws):
    [result] = check(ws.repo, line(title="א", status="  בתהליך ", priority="נמוך"))
    assert result.status == "ok"
    [result] = check(ws.repo, line(title="א", status="ממתין  לאישור"))
    assert result.status == "ok"


def test_empty_status_means_not_started_and_empty_priority_none(ws):
    results = check(ws.repo, line(title="א"))
    assert results[0].status == "ok"
    excel.commit_import(ws.repo, results)
    [task] = tasks(ws.repo)
    assert (task.status_name, task.status_kind, task.priority_id) == ("טרם החל", "not_started", None)


def test_empty_status_uses_the_first_active_not_started_status(ws):
    repo = ws.repo
    first = repo.add_item("status", "חדש", kind="not_started")
    repo.set_archived("status", repo.list_items("status")[0]["id"], True)  # the default "טרם החל" is archived
    excel.commit_import(repo, check(repo, line(title="א")))
    assert tasks(repo)[0].status_id == first


def test_a_database_without_a_not_started_status_gets_the_first_active_status(ws):
    repo = ws.repo
    with repo.conn:
        repo.conn.execute("UPDATE status SET kind = 'waiting' WHERE kind = 'not_started'")  # the repo refuses this
    excel.commit_import(repo, check(repo, line(title="א")))
    assert tasks(repo)[0].status_id == repo.list_items("status")[0]["id"]


def test_lookups_that_do_not_exist_are_created_and_listed(ws):
    repo = ws.repo
    repo.add_person("דנה אלון")
    row = line(
        title="א",
        type="סוג חדש",
        subject="נושא חדש",
        project="פרויקט חדש",
        issuer="דנה אלון",  # exists
        enterer="מזין חדש",
        responsible="איש חדש",
        participants="איש חדש; עוד אחד\nשלישי",
    )
    [result] = check(repo, row)
    assert result.status == "ok"
    created = {}
    for table, name in result.creates:
        created.setdefault(table, []).append(name)
    assert created == {
        "task_type": ["סוג חדש"],
        "subject": ["נושא חדש"],
        "project": ["פרויקט חדש"],
        "person": ["מזין חדש", "איש חדש", "איש חדש", "עוד אחד", "שלישי"],
    }
    assert excel.planned_lookups([result])["person"] == ["מזין חדש", "איש חדש", "עוד אחד", "שלישי"]  # once each
    assert [repo.list_items(t) for t in ("subject", "project")] == [[], []]  # validating wrote nothing
    assert [p["name"] for p in repo.list_people()] == ["דנה אלון"]


def test_names_match_existing_items_after_normalisation(ws):
    repo = ws.repo
    repo.add_item("project", "פרויקט  חומרים")
    repo.add_person("דורון")
    [result] = check(repo, line(title="א", project="פרויקט חומרים ", responsible="דורון"))
    assert result.creates == []


def test_archived_items_cannot_be_used(ws):
    repo = ws.repo
    for table, name in (("task_type", "סוג ישן"), ("subject", "נושא ישן"), ("project", "פרויקט ישן")):
        repo.set_archived(table, repo.add_item(table, name), True)
    repo.set_person_archived(repo.add_person("איש ישן"), True)
    repo.set_archived("priority", repo.list_items("priority")[0]["id"], True)
    rows = [
        line(title="א", type="סוג ישן"),
        line(title="ב", subject="נושא ישן"),
        line(title="ג", project="פרויקט ישן"),
        line(title="ד", responsible="איש ישן"),
        line(title="ה", participants="איש ישן"),
        line(title="ו", priority="מיידי"),
    ]
    results = check(repo, *rows)
    assert [r.status for r in results] == ["error"] * 6
    assert all("בארכיון" in r.messages[0] for r in results)


def test_subtopic_rules(ws):
    repo = ws.repo
    optics = repo.add_item("subject", "אופטיקה")
    repo.add_subtopic(optics, "כיול")
    chem = repo.add_item("subject", "כימיה")
    repo.add_subtopic(chem, "כיול")
    repo.add_subtopic(chem, "סינתזה")
    archived = repo.add_subtopic(chem, "ישן")
    repo.set_subtopic_archived(archived, True)
    results = check(
        repo,
        line(title="א", subject="אופטיקה", subtopic="כיול"),  # exists
        line(title="ב", subject="אופטיקה", subtopic="חדש"),  # new, under an existing subject
        line(title="ג", subject="נושא חדש", subtopic="חדש"),  # new subject and subtopic
        line(title="ד", subtopic="סינתזה"),  # the subject is taken from the only owner
        line(title="ה", subtopic="כיול"),  # two subjects have it
        line(title="ו", subtopic="לא קיים"),  # unknown and no subject
        line(title="ז", subject="כימיה", subtopic="ישן"),  # archived
    )
    assert [r.status for r in results] == ["ok", "ok", "ok", "ok", "error", "error", "error"]
    assert results[0].creates == []
    assert results[1].creates == [("subtopic", "אופטיקה / חדש")]
    assert results[2].creates == [("subject", "נושא חדש"), ("subtopic", "נושא חדש / חדש")]
    assert results[3].values["subject"] == "כימיה" and results[3].creates == []
    assert "כמה נושאים" in results[4].messages[0]
    assert "לציין" in results[5].messages[0]
    assert "בארכיון" in results[6].messages[0]


def test_subtopic_of_an_archived_subject_is_refused_not_failed_at_commit(ws):
    repo = ws.repo
    subject = repo.add_item("subject", "נושא")
    repo.add_subtopic(subject, "תת")
    repo.set_archived("subject", subject, True)
    [result] = check(repo, line(title="א", subtopic="תת"))
    assert result.status == "error" and "בארכיון" in result.messages[0]


def test_participants_and_steps_are_parsed(ws):
    [result] = check(
        ws.repo,
        line(title="א", participants=" דנה ;יואב;;דנה\n  ", steps="✓ הכנה\n\n  ביצוע  \n✓סיכום\n✓ "),
    )
    assert result.values["participants"] == ["דנה", "יואב"]
    assert result.values["steps"] == [
        {"title": "הכנה", "done": True},
        {"title": "ביצוע", "done": False},
        {"title": "סיכום", "done": True},
    ]


def test_empty_rows_are_skipped_and_numbers_match_the_file(ws):
    rows = [line(title="א"), [], line(), [None, None], line(title="ב"), line(description="בלי שם")]
    results = excel.validate_rows(ws.repo, MAPPING, rows)
    assert [(r.row, r.status) for r in results] == [(2, "ok"), (6, "ok"), (7, "error")]


def test_only_the_mapped_columns_count_and_short_rows_are_fine(ws):
    mapping = excel.auto_map(["שם המשימה", "משהו", "סטטוס"])
    rows = [["א", "x"], ["ב", "x", "בתהליך"], [None, "נתונים רק בעמודה לא ממופה"]]
    results = excel.validate_rows(ws.repo, mapping, rows)
    assert [(r.row, r.status) for r in results] == [(2, "ok"), (3, "ok")]
    assert results[1].values["status"] == "בתהליך"


def test_an_unmapped_field_is_just_empty(ws):
    mapping = excel.auto_map(["שם המשימה"])
    [result] = excel.validate_rows(ws.repo, mapping, [["א"]])
    assert result.status == "ok" and result.values["description"] == "" and result.values["current_due"] is None


# ------------------------------------------------------------------------------------------------ duplicates


def test_duplicate_of_an_existing_task(seeded):
    ws, ids = seeded
    results = check(
        ws.repo,
        line(title="  יישור  קרן בשולחן ", responsible="דנה אלון", current_due="05/12/2026"),  # same task
        line(title="יישור קרן בשולחן", responsible="דנה אלון", current_due="06/12/2026"),  # other due date
        line(title="יישור קרן בשולחן", responsible="יואב ברק", current_due="2026-12-05"),  # other person
        line(title="יישור קרן בשולחן", current_due="2026-12-05"),  # nobody
        line(title="כיול מד הספק", responsible="יואב ברק", current_due=datetime(2026, 12, 31)),  # Excel date
    )
    assert [r.status for r in results] == ["duplicate", "ok", "ok", "ok", "duplicate"]
    assert "כבר קיימת" in results[0].messages[0]


def test_duplicate_matching_ignores_niqqud_final_letters_and_case(ws):
    add_task(ws.repo, "Test מְשִׂימָה סוף", current_due="2026-12-05")
    [result] = check(ws.repo, line(title="test משימה סוף", current_due="2026-12-05"))
    assert result.status == "duplicate"


def test_an_archived_task_also_counts_as_existing(seeded):
    ws, _ = seeded
    [result] = check(ws.repo, line(title="משימה ישנה"))
    assert result.status == "duplicate" and "בארכיון" in result.messages[0]


def test_duplicate_inside_the_file(ws):
    results = check(
        ws.repo,
        line(title="א", responsible="דנה", current_due="2026-12-05"),
        line(title="ב"),
        line(title="א ", responsible="דנה", current_due="05/12/2026"),
        line(title="א", responsible="דנה", current_due="2026-12-06"),
        line(title="ב"),  # two rows without due date and person are equal too
    )
    assert [r.status for r in results] == ["ok", "ok", "duplicate", "ok", "duplicate"]
    assert "שורה 2" in results[2].messages[0] and "שורה 3" in results[4].messages[0]


def test_an_invalid_row_is_not_a_duplicate_source_and_errors_win_over_duplicates(ws):
    add_task(ws.repo, "קיימת")
    results = check(
        ws.repo,
        line(title="חדשה", status="לא קיים"),
        line(title="חדשה"),  # the first row is invalid, so this one is not its duplicate
        line(title="קיימת", status="לא קיים"),  # an error, not a duplicate
    )
    assert [r.status for r in results] == ["error", "ok", "error"]


# ------------------------------------------------------------------------------------------------ commit


def test_commit_creates_the_tasks_and_what_they_need(ws):
    repo = ws.repo
    repo.add_person("דנה אלון")
    rows = [
        line(
            title="משימה מלאה",
            description="תיאור",
            notes="הערות",
            folder="D:\\x",
            type="מחקר ופיתוח",
            subject="אופטיקה",
            subtopic="יישור",
            project="פרויקט א",
            issuer="דנה אלון",
            enterer="נועה",
            responsible="יואב",
            participants="נועה; דנה אלון",
            received="01/11/2026",
            start="2026-11-02",
            original_due="2026-12-01",
            current_due=datetime(2026, 12, 20),
            priority="גבוה",
            status="בתהליך",
            steps="✓ שלב א\nשלב ב",
        ),
        line(title="משימה ריקה"),
    ]
    results = check(repo, *rows)
    summary = excel.commit_import(repo, results)
    assert (summary.created_tasks, summary.skipped_duplicates, summary.skipped_errors) == (2, 0, 0)
    assert {t: set(n) for t, n in summary.created_lookups.items()} == {
        "person": {"יואב", "נועה"},
        "subject": {"אופטיקה"},
        "subtopic": {"אופטיקה / יישור"},
        "project": {"פרויקט א"},
    }
    assert {t: set(n) for t, n in excel.planned_lookups(results).items()} == {
        t: set(n) for t, n in summary.created_lookups.items() if t != "task_type"
    }
    full, empty = tasks(repo)
    assert (full.title, full.description, full.notes, full.folder) == ("משימה מלאה", "תיאור", "הערות", "D:\\x")
    assert (full.type_name, full.subject_name, full.subtopic_name) == ("מחקר ופיתוח", "אופטיקה", "יישור")
    assert (full.project_name, full.issuer_name, full.responsible_name) == ("פרויקט א", "דנה אלון", "יואב")
    assert full.enterer_name == "נועה" and empty.enterer_name == ""
    assert (full.received_date, full.start_date, full.original_due, full.current_due) == (
        "2026-11-01", "2026-11-02", "2026-12-01", "2026-12-20",
    )  # fmt: skip
    assert (full.priority_name, full.status_name, full.steps_done, full.steps_total) == ("גבוה", "בתהליך", 1, 2)
    task = repo.get_task(full.id)
    assert sorted(p["name"] for p in repo.list_people() if p["id"] in task["participants"]) == ["דנה אלון", "נועה"]
    assert [(s["title"], s["done"]) for s in task["steps"]] == [("שלב א", True), ("שלב ב", False)]
    assert (empty.status_name, empty.current_due, empty.original_due) == ("טרם החל", None, None)
    assert "task_type" not in summary.created_lookups  # an existing type is not created again


def test_commit_never_changes_existing_tasks(seeded):
    ws, ids = seeded
    before = tasks(ws.repo)
    steps_before = ws.repo.get_task(ids["t1"])
    rows = [
        line(title="יישור קרן בשולחן", responsible="דנה אלון", current_due="05/12/2026", notes="אחר"),  # duplicate
        line(title="חדשה"),
    ]
    summary = excel.commit_import(ws.repo, check(ws.repo, *rows), duplicates="skip")
    after = tasks(ws.repo)
    assert after[: len(before)] == before and len(after) == len(before) + 1
    assert ws.repo.get_task(ids["t1"]) == steps_before
    assert (summary.created_tasks, summary.skipped_duplicates) == (1, 1)


def test_duplicates_are_skipped_by_default_and_imported_on_request(seeded):
    ws, _ = seeded
    rows = [line(title="כיול מד הספק", responsible="יואב ברק", current_due="2026-12-31"), line(title="א"), line(title="א")]
    results = check(ws.repo, *rows)
    assert [r.status for r in results] == ["duplicate", "ok", "duplicate"]
    skipped = excel.commit_import(ws.repo, results)
    assert (skipped.created_tasks, skipped.skipped_duplicates) == (1, 2)
    imported = excel.commit_import(ws.repo, results, duplicates="import")
    assert (imported.created_tasks, imported.skipped_duplicates) == (3, 0)
    assert [t.title for t in tasks(ws.repo)].count("כיול מד הספק") == 2


def test_planned_lookups_depend_on_the_duplicate_choice(ws):
    add_task(ws.repo, "כפולה")
    results = check(ws.repo, line(title="כפולה", subject="נושא רק בכפולה"), line(title="חדשה", subject="נושא א"))
    assert excel.planned_lookups(results) == {"subject": ["נושא א"]}
    assert excel.planned_lookups(results, "import") == {"subject": ["נושא רק בכפולה", "נושא א"]}
    assert excel.commit_import(ws.repo, results).created_lookups == {"subject": ["נושא א"]}


def test_error_rows_are_never_imported(ws):
    results = check(ws.repo, line(title="טובה"), line(title="רעה", status="לא קיים"), line())
    summary = excel.commit_import(ws.repo, results, duplicates="import")
    assert (summary.created_tasks, summary.skipped_errors) == (1, 1)
    assert [t.title for t in tasks(ws.repo)] == ["טובה"]


def test_commit_is_one_atomic_transaction(ws):
    repo = ws.repo
    changes = []
    repo.on_change = lambda: changes.append(1)
    types_before = [t["name"] for t in repo.list_items("task_type")]
    rows = [
        line(title="א", type="סוג חדש", responsible="איש חדש", subject="נושא", subtopic="תת"),
        line(title="ב", project="פרויקט חדש"),
        line(title="ג"),
    ]
    results = check(repo, *rows)
    results[2].values["title"] = ""  # the third row fails when it is saved
    with pytest.raises(UserError):
        excel.commit_import(repo, results)
    assert tasks(repo) == []
    assert [repo.list_items(t) for t in ("subject", "project")] == [[], []]
    assert [t["name"] for t in repo.list_items("task_type")] == types_before
    assert repo.list_people() == [] and repo.list_subtopics() == []
    assert not repo.conn.in_transaction and changes == [] and repo.dirty is False
    results[2].values["title"] = "ג"
    excel.commit_import(repo, results)
    assert len(tasks(repo)) == 3 and changes == [1]  # a successful import announces ONE change


def test_commit_fails_cleanly_when_a_name_became_archived_after_the_preview(ws):
    repo = ws.repo
    subject = repo.add_item("subject", "נושא")
    results = check(repo, line(title="א"), line(title="ב", subject="נושא"))
    repo.set_archived("subject", subject, True)
    with pytest.raises(UserError, match="ארכיון"):
        excel.commit_import(repo, results)
    assert tasks(repo) == []


def test_commit_fails_cleanly_when_a_status_vanished(ws):
    results = check(ws.repo, line(title="א", status="בתהליך"))
    results[0].values["status"] = "לא קיים"
    with pytest.raises(UserError, match="לא קיים"):
        excel.commit_import(ws.repo, results)
    assert tasks(ws.repo) == []


def test_commit_rejects_an_unknown_duplicate_mode(ws):
    with pytest.raises(ValueError):
        excel.commit_import(ws.repo, [], duplicates="ask")


def test_commit_of_nothing_changes_nothing(ws):
    summary = excel.commit_import(ws.repo, [])
    assert summary == excel.ImportSummary()
    assert ws.repo.dirty is False


# ------------------------------------------------------------------------------------------------ round trip


def comparable(repo):
    rows = []
    for t in tasks(repo):
        task = repo.get_task(t.id)
        people = {p["id"]: p["name"] for p in repo.list_people(include_archived=True)}
        rows.append(
            (
                t.title, t.description, t.notes, t.folder, t.type_name, t.subject_name, t.subtopic_name,
                t.project_name, t.issuer_name, t.enterer_name, t.responsible_name, t.priority_name, t.status_name,
                t.received_date, t.start_date, t.original_due, t.current_due, t.completed_date,
                sorted(people[i] for i in task["participants"]),
                [(s["title"], s["done"]) for s in task["steps"] if s["kind"] == "step"],  # folders are not exported
            )
        )  # fmt: skip
    return rows


def test_export_then_import_into_a_fresh_workspace_gives_the_same_tasks(seeded, tmp_path):
    ws, _ = seeded
    active = [t for t in tasks(ws.repo) if not t.archived]
    path = tmp_path / "round.xlsx"
    excel.write_tasks_workbook(path, export_all(ws.repo, active))

    other = create_workspace(str(tmp_path), "יעד")
    try:
        headers, rows = excel.read_workbook(path)["משימות"]
        results = excel.validate_rows(other.repo, excel.auto_map(headers), rows)
        assert [r.status for r in results] == ["ok", "ok"]
        excel.commit_import(other.repo, results)
        assert comparable(other.repo) == comparable(ws.repo)[:2]
        assert [p["name"] for p in other.repo.list_people()] == ["גיל שחר", "דנה אלון", "יואב ברק"]
    finally:
        other.close()


def test_the_demo_workspace_survives_a_round_trip(demo_ws, tmp_path):
    repo = demo_ws.repo
    active = [t for t in tasks(repo) if not t.archived]
    assert len(active) > 50
    path = tmp_path / "demo.xlsx"
    excel.write_tasks_workbook(path, export_all(repo, active))
    other = create_workspace(str(tmp_path), "יעד")
    try:
        headers, rows = excel.read_workbook(path)["משימות"]
        results = excel.validate_rows(other.repo, excel.auto_map(headers), rows)
        assert {r.status for r in results} <= {"ok", "duplicate"}
        excel.commit_import(other.repo, results, duplicates="import")
        expected = [c for c, t in zip(comparable(repo), tasks(repo), strict=True) if not t.archived]
        assert comparable(other.repo) == expected
    finally:
        other.close()


def test_the_refreshed_workbook_cannot_bring_archived_tasks_back(seeded):
    ws, _ = seeded
    excel.refresh_workbook(ws, export_all(ws.repo))  # includes the archived task
    headers, rows = excel.read_workbook(ws.workbook_path)["משימות"]
    results = excel.validate_rows(ws.repo, excel.auto_map(headers), rows)
    assert [r.status for r in results] == ["duplicate"] * 3  # all three already exist
    assert excel.commit_import(ws.repo, results).created_tasks == 0


# ------------------------------------------------------------------------------------------------ project template


def sheet_headers(book, name):
    return [c.value for c in book[name][1]]


def test_template_layout(tmp_path):
    path = tmp_path / "template.xlsx"
    excel.write_project_template(path)
    book = load_workbook(path)
    assert book.sheetnames == ["הוראות", "פרויקט", "משימות"]
    assert all(book[name].sheet_view.rightToLeft for name in book.sheetnames)
    assert sheet_headers(book, "פרויקט") == ["שם הפרויקט", "תיקייה"]
    task_headers = sheet_headers(book, "משימות")
    assert task_headers == [h for k, h in excel.IMPORT_FIELDS if k != "project"]
    assert "מספר משימה" not in task_headers and "פרויקט" not in task_headers
    assert book["משימות"].freeze_panes == "A2" and book["משימות"].max_row == 1
    assert book["פרויקט"].max_row == 1  # no example data that could be imported by accident


def test_template_instructions_are_complete(tmp_path):
    path = tmp_path / "template.xlsx"
    excel.write_project_template(path, statuses=["חדש", "=מסוכן"], priorities=["P1", "P2"])
    sheet = load_workbook(path)["הוראות"]
    text = "\n".join(str(c.value) for c in sheet["A"] if c.value)
    for expected in ("חדש", "=מסוכן", "P1, P2", "שם הפרויקט".replace("שם ", ""), "Alt+Enter", "כפילות", "אישור"):
        assert expected in text
    for _, header in excel.IMPORT_FIELDS:
        if header != "פרויקט":
            assert header in text  # every column is explained
    assert all(c.data_type == "s" for c in sheet["A"] if c.value)  # no formula in the instructions


def test_template_defaults_list_the_standard_statuses_and_priorities(tmp_path):
    path = tmp_path / "template.xlsx"
    excel.write_project_template(path)
    text = "\n".join(str(c.value) for c in load_workbook(path)["הוראות"]["A"] if c.value)
    for name in ("טרם החל", "בתהליך", "הושלם", "בוטל", "ממתין לאישור", "מיידי", "גבוה", "בינוני", "נמוך", "ללא דחיפות"):
        assert name in text


def filled_template(tmp_path, project="פרויקט נחל", folder="D:\\Nahal", task_rows=()):
    path = tmp_path / "filled.xlsx"
    excel.write_project_template(path)
    book = load_workbook(path)
    book["פרויקט"].append([project, folder])
    headers = sheet_headers(book, "משימות")
    for task in task_rows:
        book["משימות"].append([task.get(h) for h in headers])
    book.save(path)
    return path


def import_project(repo, path, duplicates="skip"):
    sheets = excel.read_workbook(path)
    name, folder = excel.project_info(sheets)
    headers, rows = sheets["משימות"]
    results = excel.validate_rows(repo, excel.auto_map(headers), rows, project_name=name)
    return results, excel.commit_import(repo, results, duplicates, project_folder=folder)


def test_a_filled_template_loads_back_through_the_project_import(ws, tmp_path):
    path = filled_template(
        tmp_path,
        task_rows=[
            {"שם המשימה": "הקמת מעבדה", "אחראי משימה": "דנה", "מועד יעד נוכחי": datetime(2026, 12, 31), "סטטוס": "בתהליך"},
            {"שם המשימה": "רכישת ציוד", "שלבי ביצוע": "✓ הצעת מחיר\nהזמנה", "פרויקט": "מתעלמים"},
        ],
    )  # fmt: skip
    results, summary = import_project(ws.repo, path)
    assert [r.status for r in results] == ["ok", "ok"] and summary.created_tasks == 2
    assert summary.created_lookups["project"] == ["פרויקט נחל"]
    [project] = ws.repo.list_items("project")
    assert (project["name"], project["folder"]) == ("פרויקט נחל", "D:\\Nahal")
    assert {t.project_name for t in tasks(ws.repo)} == {"פרויקט נחל"}  # also when the sheet names another one
    assert [t.steps_total for t in tasks(ws.repo)] == [0, 2]


def test_an_existing_project_is_matched_by_name_and_left_alone(seeded, tmp_path):
    ws, ids = seeded
    path = filled_template(tmp_path, project="פרויקט  אורון", folder="D:\\Other", task_rows=[{"שם המשימה": "חדשה"}])
    _, summary = import_project(ws.repo, path)
    assert "project" not in summary.created_lookups
    assert [p["folder"] for p in ws.repo.list_items("project")] == ["D:\\Oron"]
    assert tasks(ws.repo)[-1].project_id == ids["project"]


def test_importing_the_same_project_file_twice_flags_every_task(ws, tmp_path):
    path = filled_template(tmp_path, task_rows=[{"שם המשימה": "א"}, {"שם המשימה": "ב"}])
    import_project(ws.repo, path)
    results, summary = import_project(ws.repo, path)
    assert [r.status for r in results] == ["duplicate", "duplicate"] and summary.created_tasks == 0


def test_project_info_refuses_files_that_are_not_templates(tmp_path):
    other = make_book(tmp_path / "other.xlsx", {"משימות": [["שם המשימה"]]})
    with pytest.raises(UserError, match="תבנית"):
        excel.project_info(excel.read_workbook(other))
    nameless = filled_template(tmp_path, project="  ")
    with pytest.raises(UserError, match="שם הפרויקט"):
        excel.project_info(excel.read_workbook(nameless))


def test_project_info_reads_name_and_folder_by_header(tmp_path):
    path = make_book(
        tmp_path / "p.xlsx",
        {"פרויקט": [["תיקייה", "שם הפרויקט"], ["D:\\x", " פרויקט   א "]], "משימות": [["שם המשימה"]]},
    )
    assert excel.project_info(excel.read_workbook(path)) == ("פרויקט א", "D:\\x")


# ------------------------------------------------------------------------------------------------ tasks template


def test_tasks_template_has_one_column_per_imported_field_in_order(tmp_path):
    path = tmp_path / "tasks.xlsx"
    excel.write_tasks_template(path)
    book = load_workbook(path)
    assert book.sheetnames == ["הוראות", "משימות"]
    assert all(book[name].sheet_view.rightToLeft for name in book.sheetnames)
    assert sheet_headers(book, "משימות") == HEADERS
    assert HEADERS == [
        "שם המשימה", "תיאור", "סוג משימה", "נושא", "תת־נושא", "פרויקט", "נותן המשימה", "מזין המשימה", "אחראי משימה",
        "משתתפים נוספים", "תאריך קבלה", "תאריך התחלה", "מועד יעד מקורי", "מועד יעד נוכחי", "תאריך השלמה",
        "עדיפות", "סטטוס", "שלבי ביצוע", "הערות", "תיקייה",
    ]  # fmt: skip
    sheet = book["משימות"]
    assert sheet.freeze_panes == "A2" and sheet.max_row == 1  # no example row that could be imported by accident
    assert all(sheet.cell(1, c).font.bold for c in range(1, len(HEADERS) + 1))
    assert excel.auto_map(sheet_headers(book, "משימות")) == dict(zip(MAPPING, range(len(HEADERS))))


def test_tasks_template_instructions_explain_every_column_and_rule(tmp_path):
    path = tmp_path / "tasks.xlsx"
    excel.write_tasks_template(path, statuses=["חדש", "=מסוכן"], priorities=["P1", "P2"])
    sheet = load_workbook(path)["הוראות"]
    text = "\n".join(str(c.value) for c in sheet["A"] if c.value)
    for header in HEADERS:
        assert header in text  # every column is explained, the project included
    for expected in (
        "חדש, =מסוכן", "P1, P2", "Alt+Enter", "31/12/2026", "✓", "(;)", "אישור", "תצוגה מקדימה", "כפילות", "ארכיון",
        "לעולם אינו משנה או מוחק", "הוספת משימה", "העלאת רשימת משימות מקובץ Excel", "תת־נושא: חייב להופיע יחד עם נושא",
    ):  # fmt: skip
        assert expected in text, expected
    assert all(c.data_type == "s" for c in sheet["A"] if c.value)  # no formula in the instructions


def test_tasks_template_defaults_list_the_standard_statuses_and_priorities(tmp_path):
    path = tmp_path / "tasks.xlsx"
    excel.write_tasks_template(path)
    text = "\n".join(str(c.value) for c in load_workbook(path)["הוראות"]["A"] if c.value)
    for name in ("טרם החל", "בתהליך", "הושלם", "בוטל", "ממתין לאישור", "מיידי", "גבוה", "בינוני", "נמוך", "ללא דחיפות"):
        assert name in text


def test_a_workspace_without_priorities_says_so_instead_of_listing_the_defaults(tmp_path):
    path = tmp_path / "tasks.xlsx"
    excel.write_tasks_template(path, statuses=["חדש"], priorities=[])
    text = "\n".join(str(c.value) for c in load_workbook(path)["הוראות"]["A"] if c.value)
    assert "אין עדיפויות פעילות" in text and "מיידי" not in text and "• סטטוס: חדש." in text


def test_both_templates_share_the_rules_of_the_lists(tmp_path):
    excel.write_project_template(tmp_path / "p.xlsx", ["חדש"], ["P1"])
    excel.write_tasks_template(tmp_path / "t.xlsx", ["חדש"], ["P1"])
    texts = [
        [str(c.value) for c in load_workbook(tmp_path / name)["הוראות"]["A"] if c.value] for name in ("p.xlsx", "t.xlsx")
    ]
    for line in ("• סטטוס: חדש.", "• עדיפות: P1."):
        assert all(any(t.startswith(line) for t in lines) for lines in texts), line


def test_tasks_template_in_a_missing_folder_is_a_hebrew_error(tmp_path):
    with pytest.raises(UserError, match="התיקייה קיימת"):
        excel.write_tasks_template(tmp_path / "missing" / "tasks.xlsx")


def filled_tasks_template(tmp_path, rows) -> Path:
    path = tmp_path / "filled tasks.xlsx"
    excel.write_tasks_template(path)
    book = load_workbook(path)
    for row in rows:
        book["משימות"].append([row.get(header) for header in HEADERS])
    book.save(path)
    return path


def test_a_filled_tasks_template_loads_back_through_the_import(ws, tmp_path):
    repo = ws.repo
    repo.add_person("דנה אלון")
    path = filled_tasks_template(
        tmp_path,
        [
            {
                "שם המשימה": "הקמת סביבת בדיקה", "תיאור": "שורה א\nשורה ב", "סוג משימה": "סוג חדש לגמרי",
                "נושא": "אופטיקה", "תת־נושא": "יישור", "פרויקט": "פרויקט נחל", "נותן המשימה": "דנה אלון",
                "מזין המשימה": "נועה לוי", "אחראי משימה": "יואב ברק", "משתתפים נוספים": "נועה לוי; דנה אלון",
                "תאריך קבלה": datetime(2026, 11, 1), "תאריך התחלה": "02/11/2026", "מועד יעד מקורי": "2026-12-01",
                "מועד יעד נוכחי": datetime(2026, 12, 20), "תאריך השלמה": None, "עדיפות": "גבוה", "סטטוס": "בתהליך",
                "שלבי ביצוע": "✓ שלב ראשון\nשלב שני", "הערות": "הערה", "תיקייה": "D:\\Nahal\\בדיקות",
            },
            {"שם המשימה": "משימה בלי פרטים"},
            {"שם המשימה": "משימה עם סטטוס שלא קיים", "סטטוס": "לא קיים"},
        ],
    )  # fmt: skip
    sheets = excel.read_workbook(path)
    headers, rows = sheets["משימות"]
    assert headers == HEADERS and len(rows) == 3
    mapping = excel.auto_map(headers)
    assert all(index is not None for index in mapping.values())
    results = excel.validate_rows(repo, mapping, rows)
    assert [r.status for r in results] == ["ok", "ok", "error"]
    assert "לא קיים" in results[2].messages[0] and "סטטוס" in results[2].messages[0]
    assert {t: set(n) for t, n in excel.planned_lookups(results).items()} == {
        "person": {"יואב ברק", "נועה לוי"}, "task_type": {"סוג חדש לגמרי"}, "subject": {"אופטיקה"},
        "subtopic": {"אופטיקה / יישור"}, "project": {"פרויקט נחל"},
    }  # fmt: skip

    summary = excel.commit_import(repo, results)
    assert (summary.created_tasks, summary.skipped_duplicates, summary.skipped_errors) == (2, 0, 1)
    full, plain = tasks(repo)
    assert (full.title, full.description, full.notes, full.folder) == (
        "הקמת סביבת בדיקה", "שורה א\nשורה ב", "הערה", "D:\\Nahal\\בדיקות",
    )  # fmt: skip
    assert (full.type_name, full.subject_name, full.subtopic_name, full.project_name) == (
        "סוג חדש לגמרי", "אופטיקה", "יישור", "פרויקט נחל",
    )  # fmt: skip
    assert (full.issuer_name, full.enterer_name, full.responsible_name) == ("דנה אלון", "נועה לוי", "יואב ברק")
    assert (full.received_date, full.start_date, full.original_due, full.current_due, full.completed_date) == (
        "2026-11-01", "2026-11-02", "2026-12-01", "2026-12-20", None,
    )  # fmt: skip  # Excel dates and text dates alike
    assert (full.priority_name, full.status_name, full.steps_done, full.steps_total) == ("גבוה", "בתהליך", 1, 2)
    task = repo.get_task(full.id)
    assert sorted(p["name"] for p in repo.list_people() if p["id"] in task["participants"]) == ["דנה אלון", "נועה לוי"]
    assert [(s["title"], s["done"]) for s in task["steps"]] == [("שלב ראשון", True), ("שלב שני", False)]
    assert (plain.title, plain.status_name, plain.priority_name) == ("משימה בלי פרטים", "טרם החל", "")

    again = excel.validate_rows(repo, mapping, rows)  # uploading the same file again changes nothing
    assert [r.status for r in again] == ["duplicate", "duplicate", "error"]
    assert excel.commit_import(repo, again).created_tasks == 0 and len(tasks(repo)) == 2


# ------------------------------------------------------------------------------------------------ no network


def test_the_excel_module_has_no_network_code():
    tree = ast.parse(Path(excel.__file__).read_text(encoding="utf-8"))
    imported = {
        alias.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for alias in n.names
    } | {n.module.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module}
    assert not imported & {"socket", "ssl", "urllib", "http", "requests", "smtplib", "ftplib", "PySide6"}


# ------------------------------------------------------------------------------------------------ lazy openpyxl


def run_python(code: str, *args: str) -> None:
    """Runs `code` in a fresh interpreter (the modules loaded by this test run would hide what it checks)."""
    env = {**os.environ, "QT_QPA_PLATFORM": "offscreen", "PYTHONPATH": str(ROOT), "PYTHONUTF8": "1"}
    subprocess.run(
        [sys.executable, "-c", code, *args], cwd=ROOT, env=env, check=True, capture_output=True, timeout=120
    )


def test_the_windows_and_the_excel_dialogs_do_not_load_the_excel_library():
    """openpyxl (and defusedxml, which it brings) take a quarter of a second to import: starting the program, opening
    a workspace and showing its menus must not pay for them; the first workbook that is written or read does."""
    run_python(
        "import sys\n"
        "import manager_ist.ui.launcher, manager_ist.ui.main_window, manager_ist.ui.excel_ui\n"
        "from manager_ist import excel\n"
        "assert 'manager_ist.excel' in sys.modules\n"
        "loaded = [name for name in ('openpyxl', 'defusedxml') if name in sys.modules]\n"
        "assert not loaded, loaded\n"
    )


def test_the_first_workbook_may_be_written_and_read_in_a_worker_thread(tmp_path):
    """The import of openpyxl happens inside the worker thread of the first Excel action (run_and_wait)."""
    run_python(
        "import sys, threading\n"
        "from manager_ist import excel\n"
        "assert 'openpyxl' not in sys.modules\n"
        "template, tasks, failures = sys.argv[1] + '/template.xlsx', sys.argv[1] + '/tasks.xlsx', []\n"
        "def work():\n"
        "    try:\n"
        "        excel.write_tasks_template(template)\n"
        "        excel.write_tasks_workbook(tasks, [])\n"
        "        headers, rows = excel.read_workbook(template)[excel.TASKS_SHEET]\n"
        "        assert headers == [header for _, header in excel.IMPORT_FIELDS] and rows == []\n"
        "        assert list(excel.read_workbook(tasks)) == [excel.TASKS_SHEET, excel.SUMMARY_SHEET]\n"
        "    except BaseException as error:\n"
        "        failures.append(repr(error))\n"
        "thread = threading.Thread(target=work)\n"
        "thread.start()\n"
        "thread.join()\n"
        "assert not failures, failures\n"
        "assert 'openpyxl' in sys.modules\n",
        str(tmp_path),
    )
