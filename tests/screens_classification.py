"""Screen registrations for the classification area (merged into tests/screens.py).

The page is registered once per tab (filled), once per tab on an empty workspace and read-only, so the walker checks
the Hebrew-only text, RTL direction and clipping of every state a user can reach. The five tab widgets are part of the
page and are covered through it (``EXEMPT``: they cannot be built without a page).
"""

from __future__ import annotations

from helpers_classification import populate
from researchmanager.core import workspace as ws
from researchmanager.ui.editors.classification_editors import (
    NamedItemDialog,
    ParentChooserDialog,
    StatusLabelDialog,
    SubjectDialog,
)
from researchmanager.ui.pages.classification import TAB_KEYS, ClassificationPage
from screen_env import ScreenEnv, open_session  # noqa: F401


def _page(env, tab: str, *, filled: bool = True, read_only: bool = False):
    """The page on one tab. Filled pages get sample data first (through a writable session)."""
    if filled:
        writer = open_session(env)
        populate(writer)
        writer.close()
        env.sessions.remove(writer)
        session = open_session(env, read_only=read_only)
    else:
        path = env.workspace.with_name("empty-classification.rmdb")
        if not path.exists():
            ws.create_workspace(path, "סביבה ריקה", actor="בודק", seed=None)
        session = ws.open_workspace(path, read_only=read_only, actor="בודק")
        env.sessions.append(session)
    page = ClassificationPage(env.controller, session)
    page.show_tab(tab)
    return page


def _writable(env):
    session = open_session(env)
    ids = populate(session)
    return session, ids


def named_new(env):
    return NamedItemDialog(_writable(env)[0], "category")


def named_edit(env):
    session, ids = _writable(env)
    return NamedItemDialog(session, "priority", item_id=ids["priority"]["גבוהה"])


def named_read_only(env):
    session, ids = _writable(env)
    return NamedItemDialog(session, "tag", item_id=ids["tag"]["דחוף ללקוח"], read_only=True)


def subject_new(env):
    session, ids = _writable(env)
    return SubjectDialog(session, parent_id=ids["subject"]["כימיה"])


def subject_edit(env):
    session, ids = _writable(env)
    return SubjectDialog(session, subject_id=ids["subject"]["סינתזה"])


def status_new(env):
    session, _ids = _writable(env)
    return StatusLabelDialog(session, semantic="in_progress")


def status_edit(env):
    session, ids = _writable(env)
    return StatusLabelDialog(session, label_id=ids["status"]["בביצוע"])


def chooser(env):
    session, ids = _writable(env)
    return ParentChooserDialog(session, subject_id=ids["subject"]["סינתזה"], current_parent_id=ids["subject"]["כימיה"])


SCREENS: dict[str, list] = {
    "ClassificationPage": [
        *[lambda env, key=key: _page(env, key) for key in TAB_KEYS],
        *[lambda env, key=key: _page(env, key, filled=False) for key in TAB_KEYS],
        lambda env: _page(env, "category", read_only=True),
        lambda env: _page(env, "subject", read_only=True),
        lambda env: _page(env, "status", read_only=True),
    ],
    "NamedItemDialog": [named_new, named_edit, named_read_only],
    "SubjectDialog": [subject_new, subject_edit],
    "StatusLabelDialog": [status_new, status_edit],
    "ParentChooserDialog": [chooser],
}
EXEMPT: set[str] = {"ClassificationTab", "TreeTab", "NamedItemsTab", "SubjectsTab", "StatusLabelsTab"}
MIN_SIZE: dict[str, tuple[int, int]] = {"ClassificationPage": (960 - 220, 600 - 90)}
