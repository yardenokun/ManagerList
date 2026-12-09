"""Screen registrations for the classification area (merged into tests/screens.py).

Add every QWidget subclass this area adds under researchmanager/ui (pages, dialogs, editors) here, with one or more
factories ``factory(env) -> widget`` (see tests/screen_env.py). Use ``open_session(env)`` for pages. Building blocks
without text of their own go into EXEMPT.
"""

from __future__ import annotations

from researchmanager.ui.pages.classification import ClassificationPage
from screen_env import ScreenEnv, open_session  # noqa: F401

SCREENS: dict[str, list] = {
    "ClassificationPage": [lambda env: ClassificationPage(env.controller, open_session(env))],
}
EXEMPT: set[str] = set()
MIN_SIZE: dict[str, tuple[int, int]] = {}
