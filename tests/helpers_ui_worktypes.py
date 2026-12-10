"""Helpers for the work type / custom field UI tests and screen factories (plain module, imported by name).

``ensure_demo_type`` builds a realistic experiment-like type with ten fields of every kind through the real
services. It is idempotent (looked up by name), so screen factories can call it any number of times on one workspace.
"""

from __future__ import annotations

import itertools

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QAbstractScrollArea, QAbstractSpinBox, QApplication, QComboBox, QWidget

from researchmanager.core import people as people_service
from researchmanager.core import worktypes as wt

DEMO_TYPE_NAME = "ניסוי מעבדה (דוגמה)"
DEMO_PEOPLE = (("דנה כהן", False), ("אבי לוי", False), ("רונית שלום", True))
EQUIPMENT = ("מיקרוסקופ", "צנטריפוגה", "ספקטרופוטומטר", "תנור ייבוש")
OUTCOMES = ("הצליח", "נכשל", "לא חד-משמעי")


def type_text(widget: QWidget, text: str) -> None:
    """Type ``text`` into the focused ``widget`` like a user (works for Hebrew).

    ``QTest.keyClicks`` / ``qtbot.keyClicks`` terminate the whole process (fail-fast, exit code 0xC0000409) as soon as
    a character outside Latin-1 is typed (PySide6 6.8.3), so tests with Hebrew text must send the key events themselves.
    """
    for char in text:
        for kind in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
            QApplication.sendEvent(widget, QKeyEvent(kind, 0, Qt.KeyboardModifier.NoModifier, char))


def overlapping_children(root: QWidget) -> list[str]:
    """Visible sibling widgets whose rectangles overlap (a squeezed layout paints one row over the next).

    Qt's own composite widgets (scroll areas, combo boxes, spin boxes) are skipped: their parts overlap by design.
    """
    found: list[str] = []
    for parent in [root, *root.findChildren(QWidget)]:
        if not parent.isVisible() or isinstance(parent, (QAbstractScrollArea, QComboBox, QAbstractSpinBox)):
            continue
        kids = [
            kid for kid in parent.children()
            if isinstance(kid, QWidget) and not kid.isWindow() and kid.isVisibleTo(parent) and not kid.geometry().isEmpty()
        ]  # fmt: skip
        for a, b in itertools.combinations(kids, 2):
            if not a.geometry().intersected(b.geometry()).isEmpty():
                found.append(f"{type(parent).__name__}: {type(a).__name__}{a.geometry().getRect()} x "
                             f"{type(b).__name__}{b.geometry().getRect()}")  # fmt: skip
    return found


def ensure_people(session) -> dict[str, int]:
    """The demo people by name (the last one is archived)."""
    existing = {row["display_name"]: row["id"] for row in people_service.list_people(session.conn, True)}
    for name, archived in DEMO_PEOPLE:
        if name not in existing:
            existing[name] = people_service.create_person(session, name)
            if archived:
                people_service.archive_person(session, existing[name])
    return existing


def ensure_type(session, name: str, **kwargs) -> int:
    """The live work type called ``name`` (created when missing)."""
    for row in wt.list_work_types(session.conn, include_archived=True):
        if row["name"] == name:
            return row["id"]
    return wt.create_work_type(session, name, **kwargs)


def ensure_demo_type(session) -> tuple[int, dict[str, int]]:
    """``(work type id, {person name: id})`` of the demo experiment type with its ten fields."""
    people = ensure_people(session)
    for row in wt.list_work_types(session.conn, include_archived=True):
        if row["name"] == DEMO_TYPE_NAME:
            return row["id"], people
    type_id = wt.create_work_type(
        session, DEMO_TYPE_NAME, description="סוג לדוגמה לבדיקת הטפסים.", applies_task=True, applies_project=True,
        color="#4338ca", icon="flask",
    )
    wt.create_field(session, type_id, "מזהה ניסוי", "text", key="exp_id", required=True,
                    help_text="קוד קצר וייחודי לניסוי.", rules={"max_length": 40})  # fmt: skip
    wt.create_field(session, type_id, "שאלת מחקר", "longtext", key="question", required=True)
    wt.create_field(session, type_id, "מספר חזרות", "number", key="runs", unit="פעמים", default=3,
                    rules={"min": 1, "max": 50})  # fmt: skip
    wt.create_field(session, type_id, "טמפרטורת ריצה", "number", key="temperature", unit="°C",
                    help_text="בין מינוס 80 ל-200.", rules={"min": -80, "max": 200})  # fmt: skip
    wt.create_field(session, type_id, "תאריך ביצוע", "date", key="run_date", rules={"min": "2020-01-01"})
    wt.create_field(session, type_id, "כיול בוצע", "bool", key="calibrated", required=True)
    equipment = wt.create_field(session, type_id, "ציוד", "multichoice", key="equipment")
    ids = [wt.add_choice(session, equipment, label, color=color) for label, color in zip(
        EQUIPMENT, ("#175cd3", "#18794e", "#b45309", None), strict=True)]  # fmt: skip
    wt.archive_choice(session, ids[-1])
    outcome = wt.create_field(session, type_id, "תוצאת הניסוי", "choice", key="outcome")
    first = wt.add_choice(session, outcome, OUTCOMES[0], color="#18794e")
    wt.add_choice(session, outcome, OUTCOMES[1], color="#b42318")
    wt.add_choice(session, outcome, OUTCOMES[2])
    wt.update_field(session, outcome, default=wt.get_field(session.conn, outcome).choice(first).key)
    wt.create_field(session, type_id, "מפעיל", "person", key="operator")
    wt.create_field(session, type_id, "קישור לנתונים גולמיים", "resource", key="raw_data")
    legacy = wt.create_field(session, type_id, "מספר סידורי ישן", "text", key="legacy_serial")
    wt.archive_field(session, legacy)  # an archived field, so the table and the form show that it is skipped
    return type_id, people
