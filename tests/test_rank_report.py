"""The rank of the task givers, the urgency rule that uses it, and the personal report (report.py): the rules
at the repository level and the Excel file that is written. The windows have their own tests (tests/ui)."""

import json
import os
import re
from datetime import date, datetime

import pytest
from openpyxl import load_workbook

from manager_ist import excel, logic, report
from manager_ist.repo import MAX_RANK, UserError
from manager_ist.workspace import open_workspace

TODAY = date(2026, 6, 15)
HEBREW = re.compile("[א-ת]")


@pytest.fixture
def repo(ws):
    return ws.repo


def status_id(repo, kind):
    return next(s["id"] for s in repo.list_items("status") if s["kind"] == kind)


def priority_id(repo, name):
    return next(p["id"] for p in repo.list_items("priority") if p["name"] == name)


def task(repo, title="משימה", participants=(), steps=(), **fields):
    return repo.save_task({"title": title, **fields}, list(participants), list(steps))


def rows_of(repo):
    return repo.all_tasks(TODAY)


def refused(call, *args):
    with pytest.raises(UserError) as error:
        call(*args)
    assert HEBREW.search(str(error.value))
    return str(error.value)


def ids(rows):
    return [r.id for r in rows]


# ------------------------------------------------------------------------------------------ the rank of a person


def test_a_person_has_no_rank_until_one_is_set(repo):
    person = repo.add_person("דנה")
    assert repo.list_people() == [{"id": person, "name": "דנה", "archived": 0, "issuer_rank": None}]


def test_set_clear_and_share_a_rank(repo):
    a, b, c = (repo.add_person(name) for name in ("אבי", "בני", "גלית"))
    repo.set_issuer_rank(a, 1)
    repo.set_issuer_rank(b, 1)  # the same rank for two people is fine
    repo.set_issuer_rank(c, MAX_RANK)
    assert {p["name"]: p["issuer_rank"] for p in repo.list_people()} == {"אבי": 1, "בני": 1, "גלית": MAX_RANK}
    repo.set_issuer_rank(a, None)
    assert {p["name"]: p["issuer_rank"] for p in repo.list_people()}["אבי"] is None
    assert repo.list_people()[0]["name"] == "אבי"  # the list stays alphabetical, whatever the ranks


@pytest.mark.parametrize("bad", [0, -1, MAX_RANK + 1, "2", 2.0, True, [1]])
def test_a_rank_is_a_whole_number_from_1_to_the_maximum(repo, bad):
    person = repo.add_person("דנה")
    repo.set_issuer_rank(person, 3)
    assert str(MAX_RANK) in refused(repo.set_issuer_rank, person, bad)
    assert repo.list_people()[0]["issuer_rank"] == 3  # the stored rank is untouched


def test_a_rank_for_nobody_is_refused_and_an_archived_person_can_still_be_ranked(repo):
    assert refused(repo.set_issuer_rank, 999, 1) == "הפריט לא נמצא"
    person = repo.add_person("דנה")
    repo.set_person_archived(person, True)
    repo.set_issuer_rank(person, 2)  # his old tasks still carry his rank
    assert repo.list_people(include_archived=True)[0]["issuer_rank"] == 2


def test_setting_a_rank_is_a_change_that_marks_the_data_dirty(repo):
    person = repo.add_person("דנה")
    calls = []
    repo.on_change = lambda: calls.append(1)
    repo.set_issuer_rank(person, 4)
    assert calls == [1]


def test_every_task_row_carries_the_rank_of_its_issuer(repo):
    senior, plain = repo.add_person("בכיר"), repo.add_person("פשוט")
    repo.set_issuer_rank(senior, 1)
    by_senior = task(repo, "מבכיר", issuer_id=senior)
    by_plain = task(repo, "מפשוט", issuer_id=plain)
    by_nobody = task(repo, "ללא נותן")
    ranks = {r.id: r.issuer_rank for r in rows_of(repo)}
    assert ranks == {by_senior: 1, by_plain: None, by_nobody: None}
    repo.set_issuer_rank(plain, 7)
    assert {r.id: r.issuer_rank for r in rows_of(repo)}[by_plain] == 7  # read again from the database each time
    repo.set_person_archived(senior, True)
    assert {r.id: r.issuer_rank for r in rows_of(repo)}[by_senior] == 1  # an archived giver keeps his rank


# ------------------------------------------------------------------------------------------ the urgency rules


def test_a_new_workspace_sorts_by_priority_then_the_rank_of_the_giver_then_the_deadline(repo):
    assert repo.urgency_rules() == ["overdue", "priority", "issuer_rank", "overdue_days", "days_left"]
    assert json.loads(repo.get_setting("urgency_rules")) == repo.urgency_rules()  # stored, not just defaulted
    senior, junior = repo.add_person("בכיר"), repo.add_person("זוטר")
    repo.set_issuer_rank(senior, 1)
    repo.set_issuer_rank(junior, 5)
    high = priority_id(repo, "גבוה")
    late = task(repo, "מזוטר, מוקדם", issuer_id=junior, priority_id=high, current_due="2026-06-20")
    early = task(repo, "מבכיר, מאוחר", issuer_id=senior, priority_id=high, current_due="2026-06-30")
    nobody = task(repo, "בלי נותן, הכי מוקדם", priority_id=high, current_due="2026-06-16")
    order = logic.urgent_tasks(rows_of(repo), repo.urgency_rules())
    assert ids(order) == [early, late, nobody]  # the senior first, the unranked after every ranked giver


def test_an_older_workspace_whose_rules_were_the_old_defaults_gets_the_rank_and_one_the_user_changed_does_not(
    make_version_1, tmp_path
):
    """The upgrade puts the rank into rules that are still exactly the old defaults (so the owner's request, the
    rank of the giver decides the order, works in a workspace that already exists); a list the user changed is
    his, and the rank is only one more rule the settings offer, which counts once he switches it on."""
    workspace = open_workspace(str(make_version_1(tmp_path)))
    try:
        assert workspace.upgrade_copy is not None  # it really was upgraded
        repo = workspace.repo
        assert repo.get_setting("urgency_rules") == json.dumps(logic.DEFAULT_URGENCY)
        assert repo.urgency_rules() == logic.DEFAULT_URGENCY
        senior, junior = repo.add_person("בכיר"), repo.add_person("זוטר")
        repo.set_issuer_rank(senior, 1)
        repo.set_issuer_rank(junior, 9)
        task(repo, "מזוטר", issuer_id=junior, current_due="2026-06-20")
        task(repo, "מבכיר", issuer_id=senior, current_due="2026-06-25")
        order = [r.title for r in logic.urgent_tasks(repo.all_tasks(TODAY), repo.urgency_rules())]
        assert order[:2] == ["מבכיר", "מזוטר"]  # the rank of the giver decides before the deadline
        repo.set_urgency_rules(["overdue", "priority", "overdue_days", "days_left"])  # the user takes it off
        order = [r.title for r in logic.urgent_tasks(repo.all_tasks(TODAY), repo.urgency_rules())]
        assert order[:2] == ["מזוטר", "מבכיר"]  # and the deadline decides again
        assert repo.urgency_rules() == ["overdue", "priority", "overdue_days", "days_left"]  # kept as he set it
    finally:
        workspace.close()


def test_a_workspace_without_a_stored_rule_list_uses_the_new_default(repo):
    repo.conn.execute("DELETE FROM setting WHERE key = 'urgency_rules'")
    assert repo.urgency_rules() == logic.DEFAULT_URGENCY and "issuer_rank" in repo.urgency_rules()


# ------------------------------------------------------------------------------------------ the saved order


def test_no_order_is_saved_at_first(repo):
    person = repo.add_person("דנה")
    assert repo.person_task_order(person) == []


def test_the_saved_order_is_kept_per_person_and_replaced_by_the_next_save(repo):
    dana, noam = repo.add_person("דנה"), repo.add_person("נועם")
    first, second, third = (task(repo, f"משימה {i}") for i in range(3))
    repo.set_person_task_order(dana, [third, first, second])
    repo.set_person_task_order(noam, [second])
    assert repo.person_task_order(dana) == [third, first, second]
    assert repo.person_task_order(noam) == [second]
    repo.set_person_task_order(dana, [second, third])  # the new order replaces the old one
    assert repo.person_task_order(dana) == [second, third]
    assert repo.person_task_order(noam) == [second]  # another person's order is not touched


def test_saving_an_order_skips_unknown_and_repeated_tasks_and_refuses_unknown_people(repo):
    dana = repo.add_person("דנה")
    first, second = task(repo, "א"), task(repo, "ב")
    repo.set_person_task_order(dana, [second, 999, first, second])
    assert repo.person_task_order(dana) == [second, first]
    assert refused(repo.set_person_task_order, 999, [first]) == "הפריט לא נמצא"
    assert repo.person_task_order(dana) == [second, first]


def test_saving_an_empty_order_forgets_the_saved_one(repo):
    dana = repo.add_person("דנה")
    first = task(repo, "א")
    repo.set_person_task_order(dana, [first])
    repo.set_person_task_order(dana, [])
    assert repo.person_task_order(dana) == []


def test_reset_forgets_only_that_persons_order(repo):
    dana, noam = repo.add_person("דנה"), repo.add_person("נועם")
    first = task(repo, "א")
    repo.set_person_task_order(dana, [first])
    repo.set_person_task_order(noam, [first])
    repo.reset_person_task_order(dana)
    assert repo.person_task_order(dana) == [] and repo.person_task_order(noam) == [first]
    repo.reset_person_task_order(dana)  # nothing saved: nothing to do, and no error
    repo.reset_person_task_order(999)


def test_a_deleted_task_leaves_the_saved_orders(repo):
    dana = repo.add_person("דנה")
    keep, gone = task(repo, "נשארת"), task(repo, "נמחקת")
    repo.set_person_task_order(dana, [gone, keep])
    repo.set_task_archived(gone, True)
    assert repo.person_task_order(dana) == [gone, keep]  # an archived task is still a task
    assert repo.delete_tasks([gone]) == 1
    assert repo.person_task_order(dana) == [keep]


def test_saving_the_order_is_one_change_for_the_ui(repo):
    dana = repo.add_person("דנה")
    first = task(repo, "א")
    calls = []
    repo.on_change = lambda: calls.append(1)
    repo.set_person_task_order(dana, [first])
    assert calls == [1]


# ------------------------------------------------------------------------------------------ whose tasks


def test_a_person_has_the_tasks_he_is_responsible_for_or_takes_part_in(repo):
    dana, noam, giver = repo.add_person("דנה"), repo.add_person("נועם"), repo.add_person("נותן")
    mine = task(repo, "אחראית", responsible_id=dana)
    shared = task(repo, "משתתפת", responsible_id=noam, participants=[dana])
    only_gave = task(repo, "רק נתנה", responsible_id=noam, issuer_id=dana)
    only_entered = task(repo, "רק הזינה", responsible_id=noam, enterer_id=dana)
    both = task(repo, "ונתנה ואחראית", responsible_id=dana, issuer_id=dana, participants=[noam])
    others = task(repo, "של אחרים", responsible_id=noam, participants=[giver])
    nobody = task(repo, "ללא אחראי")
    rows = rows_of(repo)
    assert ids(report.person_tasks(rows, repo.task_participants(), dana)) == [mine, shared, both]
    assert ids(report.person_tasks(rows, repo.task_participants(), noam)) == [shared, only_gave, only_entered, both, others]
    assert ids(report.person_tasks(rows, repo.task_participants(), giver)) == [others]
    assert only_gave not in ids(report.person_tasks(rows, repo.task_participants(), dana))
    assert nobody not in ids(report.person_tasks(rows, repo.task_participants(), dana))


def test_closed_and_archived_tasks_are_not_in_the_report(repo):
    dana = repo.add_person("דנה")
    open_one = task(repo, "פתוחה", responsible_id=dana)
    task(repo, "הושלמה", responsible_id=dana, status_id=status_id(repo, "done"))
    task(repo, "בוטלה", responsible_id=dana, status_id=status_id(repo, "cancelled"))
    archived = task(repo, "בארכיון", responsible_id=dana)
    repo.set_task_archived(archived, True)
    waiting = task(repo, "ממתינה", responsible_id=dana, status_id=status_id(repo, "waiting"))
    blocked = task(repo, "מעוכבת", participants=[dana], status_id=status_id(repo, "blocked"))
    assert ids(report.person_tasks(rows_of(repo), repo.task_participants(), dana)) == [open_one, waiting, blocked]


def test_a_person_without_tasks_has_an_empty_report(repo):
    dana = repo.add_person("דנה")
    task(repo, "של אחר")
    assert report.person_tasks(rows_of(repo), repo.task_participants(), dana) == []
    assert report.person_tasks([], {}, dana) == []


# ------------------------------------------------------------------------------------------ the default order


def row(id, due=None, priority_rank=3, issuer_rank=None, **fields):
    return logic.TaskRow(id=id, title=f"משימה {id}", current_due=due, priority_rank=priority_rank, issuer_rank=issuer_rank, **fields)


def test_default_order_is_the_due_date_and_tasks_without_one_come_last():
    rows = [row(1, "2026-07-01"), row(2), row(3, "2026-06-01"), row(4, "2026-06-15"), row(5, "2026-12-31")]
    assert ids(report.default_order(rows)) == [3, 4, 1, 5, 2]


def test_default_order_breaks_a_tie_by_priority_then_rank_then_number():
    day = "2026-06-20"
    rows = [
        row(1, day, priority_rank=2, issuer_rank=1),
        row(2, day, priority_rank=1, issuer_rank=9),  # the higher priority wins whatever the rank
        row(3, day, priority_rank=2, issuer_rank=2),
        row(4, day, priority_rank=2),  # no rank: after the ranked ones of the same priority
        row(5, day, priority_rank=2, issuer_rank=2),  # the same rank as 3: the number decides
        row(6, day, priority_rank=2),  # the same as 4: the number decides
    ]
    assert ids(report.default_order(rows)) == [2, 1, 3, 5, 4, 6]


def test_default_order_does_not_let_a_better_rank_beat_an_earlier_date():
    rows = [row(1, "2026-06-30", issuer_rank=1), row(2, "2026-06-16", issuer_rank=50)]
    assert ids(report.default_order(rows)) == [2, 1]


def test_default_order_among_undated_tasks_uses_priority_rank_and_number():
    rows = [row(1, priority_rank=3), row(2, priority_rank=1, issuer_rank=4), row(3, priority_rank=1, issuer_rank=2)]
    assert ids(report.default_order(rows)) == [3, 2, 1]


def test_a_date_that_is_not_a_date_counts_as_no_date():
    rows = [row(1, "not a date"), row(2, "2026-06-20"), row(3, "")]
    assert ids(report.default_order(rows)) == [2, 1, 3]


def test_default_order_does_not_change_the_list_it_is_given():
    rows = [row(1, "2026-07-01"), row(2, "2026-06-01")]
    report.default_order(rows)
    assert ids(rows) == [1, 2]


def test_default_order_with_dates_written_both_ways_and_with_times():
    rows = [row(1, "2026-06-20T09:00:00"), row(2, "19/06/2026"), row(3, "2026-06-20")]
    assert ids(report.default_order(rows)) == [2, 1, 3]


# ------------------------------------------------------------------------------------------ the saved order applied


def test_without_a_saved_order_the_default_order_applies():
    rows = [row(1, "2026-07-01"), row(2, "2026-06-01")]
    assert ids(report.ordered(rows, [])) == [2, 1]


def test_the_saved_order_comes_first_and_new_tasks_follow_in_the_default_order():
    rows = [row(1, "2026-07-01"), row(2, "2026-06-01"), row(3, "2026-08-01"), row(4, "2026-05-01")]
    assert ids(report.ordered(rows, [3, 1])) == [3, 1, 4, 2]  # 4 and 2 were not saved: by date


def test_a_saved_task_that_is_no_longer_in_the_report_never_comes_back():
    rows = [row(1, "2026-07-01"), row(2, "2026-06-01")]
    assert ids(report.ordered(rows, [9, 2, 8, 1])) == [2, 1]  # 8 and 9 were closed (or are not his any more)


def test_the_saved_order_is_the_dragged_order_end_to_end(repo):
    dana = repo.add_person("דנה")
    a = task(repo, "ראשונה לפי תאריך", responsible_id=dana, current_due="2026-06-16")
    b = task(repo, "שנייה", responsible_id=dana, current_due="2026-06-20")
    c = task(repo, "שלישית", responsible_id=dana, current_due="2026-06-25")
    mine = report.person_tasks(rows_of(repo), repo.task_participants(), dana)
    assert ids(report.ordered(mine, repo.person_task_order(dana))) == [a, b, c]
    repo.set_person_task_order(dana, [c, a, b])
    assert ids(report.ordered(mine, repo.person_task_order(dana))) == [c, a, b]
    d = task(repo, "חדשה, מוקדמת", responsible_id=dana, current_due="2026-06-01")
    repo.set_task_done(a)  # closed after the order was saved
    mine = report.person_tasks(rows_of(repo), repo.task_participants(), dana)
    assert ids(report.ordered(mine, repo.person_task_order(dana))) == [c, b, d]  # a is gone, d follows the saved ones
    repo.reset_person_task_order(dana)
    assert ids(report.ordered(mine, repo.person_task_order(dana))) == [d, b, c]


# ------------------------------------------------------------------------------------------ the file


HEADERS = ["מס'", "משימה", "סוג משימה", "עדיפות", "סטטוס", 'מועד יעד (תג"ב)', "נותן המשימה", "אחראי", "התקדמות"]


def written(repo, tmp_path, name="דנה לוי", day=date(2026, 6, 15), rows=None):
    path = tmp_path / "דוח.xlsx"
    report.write_person_report(path, name, rows if rows is not None else rows_of(repo), day)
    return load_workbook(path)["דוח משימות"]


def test_the_report_columns_are_the_ones_the_owner_asked_for():
    assert [header for _key, header in report.COLUMNS] == HEADERS


def test_the_report_file_layout(repo, tmp_path):
    giver = repo.add_person("גיל")
    dana = repo.add_person("דנה לוי")
    experiments = next(t["id"] for t in repo.list_items("task_type") if t["name"] == "ניהול ניסויים")
    steps = [{"title": "הכנה", "done": True}, {"title": "ביצוע"}, {"title": "סיכום"}]
    task(repo, "כיול המד", type_id=experiments, priority_id=priority_id(repo, "גבוה"), issuer_id=giver,
         responsible_id=dana, current_due="2026-06-20", steps=steps, status_id=status_id(repo, "in_progress"))
    task(repo, "בלי שלבים ובלי תאריך", responsible_id=dana)
    path = tmp_path / "דוח.xlsx"
    mine = report.default_order(report.person_tasks(rows_of(repo), repo.task_participants(), dana))
    report.write_person_report(path, "דנה לוי", mine, date(2026, 6, 15))

    book = load_workbook(path)
    assert book.sheetnames == ["דוח משימות"]
    sheet = book["דוח משימות"]
    assert sheet.sheet_view.rightToLeft  # a right-to-left sheet
    assert sheet["A1"].value == "דוח משימות: דנה לוי" and sheet["A1"].font.bold  # the person ...
    assert sheet["A2"].value == "תאריך: 15/06/2026"  # ... and the day
    assert [c.value for c in sheet[4]] == HEADERS
    assert all(c.font.bold for c in sheet[4]) and sheet.freeze_panes == "A5"
    assert sheet.auto_filter.ref == "A4:I6"
    first, second = ([c.value for c in sheet[line]] for line in (5, 6))
    assert first == [1, "כיול המד", "ניהול ניסויים", "גבוה", "בתהליך", datetime(2026, 6, 20), "גיל", "דנה לוי", "1/3"]
    assert second == [2, "בלי שלבים ובלי תאריך", None, None, "טרם החל", None, None, "דנה לוי", None]
    assert sheet["F5"].number_format == "dd/mm/yyyy" and sheet["F5"].data_type == "d"  # a real date, not text
    assert sheet["A5"].data_type == "n"
    assert sheet.page_setup.orientation == "landscape"


def test_the_report_keeps_the_order_it_is_given_and_numbers_the_lines(repo, tmp_path):
    dana = repo.add_person("דנה")
    early = task(repo, "מוקדמת", responsible_id=dana, current_due="2026-06-16")
    late = task(repo, "מאוחרת", responsible_id=dana, current_due="2026-07-16")
    by_id = {r.id: r for r in rows_of(repo)}
    sheet = written(repo, tmp_path, rows=[by_id[late], by_id[early]])  # the user dragged the late one up
    assert [(sheet.cell(line, 1).value, sheet.cell(line, 2).value) for line in (5, 6)] == [(1, "מאוחרת"), (2, "מוקדמת")]


def test_an_empty_report_has_only_the_header(repo, tmp_path):
    sheet = written(repo, tmp_path, rows=[])
    assert sheet["A1"].value == "דוח משימות: דנה לוי" and [c.value for c in sheet[4]] == HEADERS
    assert sheet.max_row == 4 and sheet.auto_filter.ref == "A4:I4"


def test_text_that_looks_like_a_formula_stays_text(repo, tmp_path):
    dana = repo.add_person("=דנה")
    task(repo, "=SUM(A1)", responsible_id=dana)
    sheet = written(repo, tmp_path, name="=דנה", rows=rows_of(repo))
    assert sheet["A1"].value == "דוח משימות: =דנה"
    assert sheet["B5"].value == "=SUM(A1)" and sheet["B5"].data_type == "s"
    assert sheet["H5"].value == "=דנה" and sheet["H5"].data_type == "s"


def test_a_closed_excel_file_is_replaced_and_an_open_one_is_not(repo, tmp_path, monkeypatch):
    path = tmp_path / "דוח.xlsx"
    report.write_person_report(path, "דנה", [], date(2026, 6, 15))
    old = path.read_bytes()
    monkeypatch.setattr(os, "replace", lambda *_: (_ for _ in ()).throw(PermissionError()))  # Excel has it open
    with pytest.raises(excel.WorkbookLocked):
        report.write_person_report(path, "דנה", [], date(2026, 7, 1))
    monkeypatch.undo()
    assert path.read_bytes() == old and list(tmp_path.glob("*.partial")) == []


def test_the_report_module_has_no_qt_and_loads_openpyxl_only_when_it_writes():
    import subprocess
    import sys

    code = (
        "import sys; import manager_ist.report; "
        "print(sorted(m for m in sys.modules if m.startswith(('PySide6', 'openpyxl'))))"
    )
    run = subprocess.run([sys.executable, "-c", code], capture_output=True, encoding="utf-8", timeout=120, check=True,
                         cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # fmt: skip
    assert run.stdout.strip() == "[]"
