"""Screen registrations for the people area (merged into tests/screens.py).

Add every QWidget subclass this area adds under researchmanager/ui (pages, dialogs, editors) here, with one or more
factories ``factory(env) -> widget`` (see tests/screen_env.py). Use ``open_session(env)`` for pages. Building blocks
without text of their own go into EXEMPT.
"""

from __future__ import annotations

from researchmanager.ui.pages.people import PeoplePage
from screen_env import ScreenEnv, open_session  # noqa: F401

SCREENS: dict[str, list] = {
    "PeoplePage": [lambda env: PeoplePage(env.controller, open_session(env))],
}
EXEMPT: set[str] = set()
MIN_SIZE: dict[str, tuple[int, int]] = {}
