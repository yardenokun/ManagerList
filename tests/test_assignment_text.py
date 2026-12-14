"""The plain text of "הכנת הודעה להעתקה..." (manager_ist/assignment_text.py): what each line says, what is left
out when a task has nothing to say about it, and how several tasks or the "today" window are told apart."""

from __future__ import annotations

from datetime import date

from manager_ist.assignment_text import DUE_LABEL, today_text, tasks_text
from manager_ist.logic import TaskRow

TODAY = date(2026, 12, 13)


def row(task_id=1, title="כיול מד הספק", **fields) -> TaskRow:
    return TaskRow(id=task_id, title=title, **fields)


def step(title: str, kind: str = "step") -> dict:
    return {"title": title, "kind": kind}


# ------------------------------------------------------------------------------------------------ one task


def test_a_bare_task_has_only_the_greeting_the_title_and_the_closing():
    text = tasks_text([row()], {})
    assert text == 'שלום,\n\nהמשימה "כיול מד הספק" ניתנה לך\n\nבהצלחה :)'


def test_the_steps_are_numbered_in_order_and_folders_are_left_out():
    steps = [step("הכנה"), step("תיקיית חומר", kind="folder"), step("ביצוע")]
    text = tasks_text([row()], {1: steps})
    assert "השלבים אותם צריך לבצע הם:\n1. הכנה\n2. ביצוע" in text
    assert "תיקיית חומר" not in text


def test_no_real_steps_leaves_out_the_whole_heading():
    text = tasks_text([row()], {1: [step("משהו", kind="folder")]})
    assert "השלבים" not in text


def test_the_issuer_and_the_due_date_each_appear_only_when_the_task_has_them():
    text = tasks_text([row(issuer_name="דנה", current_due="2026-12-20")], {})
    assert "המשימה ניתנה על ידי: דנה" in text and f"{DUE_LABEL}: 20/12/2026" in text
    assert "המשימה ניתנה על ידי" not in tasks_text([row(issuer_name="")], {})
    assert DUE_LABEL not in tasks_text([row(current_due=None)], {})


def test_the_whole_text_in_order_for_a_full_task():
    steps = [step("הכנה"), step("ביצוע")]
    text = tasks_text([row(title="יישור קרן", issuer_name="דנה", current_due="2026-12-20")], {1: steps})
    assert text == (
        "שלום,\n\n"
        'המשימה "יישור קרן" ניתנה לך\n\n'
        "השלבים אותם צריך לבצע הם:\n1. הכנה\n2. ביצוע\n\n"
        "המשימה ניתנה על ידי: דנה\n"
        'תג"ב: 20/12/2026\n\n'
        "בהצלחה :)"
    )


def test_control_characters_and_surrounding_blank_lines_are_removed():
    text = tasks_text([row(title="כותרת", issuer_name="\x07דנה\n ")], {})
    assert "דנה" in text and "\x07" not in text


def test_a_title_with_quotes_is_shown_as_is_nothing_here_builds_a_file_format():
    text = tasks_text([row(title='דוח "סופי" 2/3')], {})
    assert 'המשימה "דוח "סופי" 2/3" ניתנה לך' in text


# ------------------------------------------------------------------------------------------------ several tasks


def test_several_tasks_are_separated_by_a_rule_with_one_greeting_and_one_closing():
    text = tasks_text([row(1, "א"), row(2, "ב")], {})
    assert text.count("שלום,") == 1 and text.count("בהצלחה :)") == 1
    assert '"א" ניתנה לך\n\n' + "-" * 20 + '\n\nהמשימה "ב"' in text


def test_each_task_keeps_only_its_own_steps():
    text = tasks_text([row(1, "א"), row(2, "ב")], {1: [step("שלב של א")]})
    assert "שלב של א" in text
    before, after = text.split("-" * 20)
    assert "שלב של א" in before and "השלבים" not in after


# ------------------------------------------------------------------------------------------------ the "today" window


def test_an_empty_today_window_gives_one_line_and_nothing_else():
    assert today_text([], [], {}, TODAY) == "אין משימות להיום."


def test_the_due_and_the_filler_sections_each_appear_only_when_they_have_a_task():
    due_only = today_text([row(1, "באיחור")], [], {}, TODAY)
    assert "משימות שמועד היעד שלהן היום או שעבר:" in due_only and "משימות חשובות נוספות" not in due_only
    fillers_only = today_text([], [row(2, "חשובה")], {}, TODAY)
    assert "משימות חשובות נוספות:" in fillers_only and "שמועד היעד" not in fillers_only


def test_the_today_window_has_one_greeting_the_date_and_one_closing():
    text = today_text([row(1, "באיחור")], [row(2, "חשובה")], {}, TODAY)
    assert text.startswith(f"שלום,\n\nמשימות להיום - {TODAY.strftime('%d/%m/%Y')}")
    assert text.endswith("בהצלחה :)")
    assert text.index("שמועד היעד") < text.index('"באיחור"') < text.index("חשובות נוספות") < text.index('"חשובה"')
