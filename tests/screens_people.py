"""Screen registrations for the people area (merged into tests/screens.py).

Every QWidget subclass the area adds under researchmanager/ui is registered here with factories
``factory(env) -> widget`` (see tests/screen_env.py): the page (filled, empty, a search without matches, read-only),
the detail card and the person editor (new, edit with the notification section open, read-only view).
Building blocks without text of their own go into EXEMPT.
"""

from __future__ import annotations

from researchmanager.core import people
from researchmanager.core import workspace as ws
from researchmanager.ui.editors.person_editor import PersonEditor
from researchmanager.ui.pages.people import PeoplePage, PersonDetailCard
from screen_env import ScreenEnv, open_session

# (name, fields) - realistic Hebrew data: niqqud, a maqaf, a homonym told apart by department, a person without
# e-mail, free-text notes with a line break.
PEOPLE = [
    ("דנה כהן", dict(email="dana.cohen@lab.example", phone="050-1234567", department="מחלקת מחקר ופיתוח",
                     role_title="חוקרת בכירה", notes="אחראית על ניסויי כיול.\nזמינה בימים א׳–ד׳.")),
    ("דנה כהן", dict(email="dana.k@qa.example", department="בקרת איכות", role_title="מנהלת איכות")),
    ("אבי לוי", dict(email="avi.levi@lab.example", department="הנדסה", role_title="מהנדס תוכנה")),
    ("רונית שָׁלוֹם", dict(email="ronit@lab.example", department="רכש", role_title="מנהלת רכש",
                           phone="052-7654321")),
    ("יוסי בן־דוד", dict(department="מעבדה", role_title="טכנאי מעבדה")),
    ("נועה מלכין", dict()),
]
ARCHIVED = ("משה פרידמן", dict(email="moshe@lab.example", department="הנדסה", role_title="מהנדס מכונות"))


def seed_people(env: ScreenEnv) -> None:
    """Add the sample people once per workspace (factories run many times on the same workspace)."""
    session = ws.open_workspace(env.workspace, read_only=False, actor="דנה כהן")
    try:
        if not people.list_people(session.conn, include_archived=True):
            for name, fields in PEOPLE:
                people.create_person(session, name, **fields)
            archived = people.create_person(session, ARCHIVED[0], **ARCHIVED[1])
            people.archive_person(session, archived)
    finally:
        session.close()


def _filled_session(env: ScreenEnv, read_only: bool = False):
    seed_people(env)
    return open_session(env, read_only=read_only)


def page_filled(env: ScreenEnv) -> PeoplePage:
    page = PeoplePage(env.controller, _filled_session(env))
    page.show_inactive.setChecked(True)
    page.select_person(page.view.table.ids()[0])
    return page


def page_empty(env: ScreenEnv) -> PeoplePage:
    """A workspace nobody was added to (its own file: the shared one is filled by the other factories)."""
    path = env.workspace.with_name(f"{env.workspace.stem}-ללא-אנשים{env.workspace.suffix}")
    if not path.exists():
        ws.create_workspace(path, "סביבה ריקה", actor="דנה כהן", seed=None)
    session = ws.open_workspace(path, read_only=False, actor="דנה כהן")
    env.sessions.append(session)
    return PeoplePage(env.controller, session)


def page_no_match(env: ScreenEnv) -> PeoplePage:
    page = PeoplePage(env.controller, _filled_session(env))
    page.search.setText("שם שלא קיים")
    page.search.flush()
    return page


def page_read_only(env: ScreenEnv) -> PeoplePage:
    page = PeoplePage(env.controller, _filled_session(env, read_only=True))
    page.select_person(page.view.table.ids()[0])
    return page


def card(env: ScreenEnv) -> PersonDetailCard:
    session = _filled_session(env)
    widget = PersonDetailCard()
    first = people.list_people(session.conn)[0]
    widget.show_person(first)
    return widget


def card_empty(env: ScreenEnv) -> PersonDetailCard:
    return PersonDetailCard()


def editor_new(env: ScreenEnv) -> PersonEditor:
    return PersonEditor(open_session(env))


def editor_edit(env: ScreenEnv) -> PersonEditor:
    session = _filled_session(env)
    person = people.list_people(session.conn)[0]
    people.set_notification_prefs(session, person["id"], {"events": {"weekly_summary": True}})
    return PersonEditor(session, person["id"], expand_notifications=True)


def editor_read_only(env: ScreenEnv) -> PersonEditor:
    session = _filled_session(env, read_only=True)
    return PersonEditor(session, people.list_people(session.conn)[0]["id"], expand_notifications=True)


SCREENS: dict[str, list] = {
    "PeoplePage": [page_filled, page_empty, page_no_match, page_read_only],
    "PersonDetailCard": [card, card_empty],
    "PersonEditor": [editor_new, editor_edit, editor_read_only],
}
EXEMPT: set[str] = {"_Disclosure"}  # a heading button + a container: the editor supplies every text
# Pages live inside the main window (minimum 960x600) minus the sidebar (210) and toolbar/banner (~90). The detail
# card lives in the page's scroll area, which is never narrower than 300 px (minus its scroll bar) and as tall as
# the card needs (it scrolls); a bare card has no scroll area, so it is given the height its sample data needs.
MIN_SIZE: dict[str, tuple[int, int]] = {"PeoplePage": (960 - 220, 600 - 90), "PersonDetailCard": (300 - 16, 640)}
