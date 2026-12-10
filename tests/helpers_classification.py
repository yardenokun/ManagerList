"""Realistic Hebrew classification data for the UI tests and screen factories.

``populate`` is idempotent and tolerant of a seeded workspace: it only creates what is missing (by name), so the
tests do not care whether the default seed has landed.
"""

from __future__ import annotations

from researchmanager.core import classification as c
from researchmanager.core.constants import STATES

CATEGORIES = [("מחקר ופיתוח", "#175cd3"), ("רכש", "#c2410c"), ("הכשרות", "#18794e"), ("תפעול", None)]
TAGS = [("דחוף ללקוח", "#b42318"), ("ממתין לאישור", "#b45309"), ("בדיקות מעבדה", None), ("אבטחת איכות", "#7e22ce")]
PRIORITIES = [("דחופה", "#b42318"), ("גבוהה", "#c2410c"), ("בינונית", "#b45309"), ("נמוכה", "#555e72")]
SUBJECTS = {
    "כימיה": ["סינתזה", "אנליטית", "ציוד מעבדה"],
    "ציוד": ["מכשור", "חומרי גלם"],
    "הכשרות": [],
}
LABELS = {
    "not_started": [("טרם התחיל", None)],
    "in_progress": [("בביצוע", "#175cd3"), ("בבדיקה", "#7e22ce")],
    "waiting": [("ממתין לאישור", "#b45309")],
    "blocked": [("חסום", "#b42318")],
    "on_hold": [("מוקפא", "#555e72")],
    "completed": [("הושלם", "#18794e")],
    "cancelled": [("בוטל", None)],
}


def _names(rows) -> set[str]:
    return {row["name"] for row in rows}


def populate(session) -> dict[str, dict[str, int]]:
    """Create the sample data that is missing; returns ``{"category": {name: id}, ...}`` for every sample name."""
    conn = session.conn
    ids: dict[str, dict[str, int]] = {"category": {}, "tag": {}, "priority": {}, "subject": {}, "status": {}}
    have = _names(c.list_categories(conn, True))
    for name, color in CATEGORIES:
        if name not in have:
            c.create_category(session, name, color=color)
    have = _names(c.list_tags(conn, True))
    for name, color in TAGS:
        if name not in have:
            c.create_tag(session, name, color=color)
    have = _names(c.list_priorities(conn, True))
    for name, color in PRIORITIES:
        if name not in have:
            c.create_priority(session, name, color=color)
    for root, children in SUBJECTS.items():
        top = {node.name: node for node in c.subject_tree(conn, True)}
        root_id = top[root].id if root in top else c.create_subject(session, root)
        have_children = {child.name for child in top[root].children} if root in top else set()
        for child in children:
            if child not in have_children:
                c.create_subject(session, child, parent_id=root_id)
    for state in STATES:
        have = _names(c.list_status_labels(conn, True))
        for name, color in LABELS[state]:
            if name not in have:
                c.create_status_label(session, name, state, color=color)
    for kind, rows in (
        ("category", c.list_categories(conn, True)),
        ("tag", c.list_tags(conn, True)),
        ("priority", c.list_priorities(conn, True)),
        ("status", c.list_status_labels(conn, True)),
    ):
        ids[kind] = {row["name"]: row["id"] for row in rows}
    ids["subject"] = {node.name: node.id for node in c.list_subjects(conn, True)}
    return ids
