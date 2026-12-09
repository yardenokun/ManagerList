"""Screen registrations for this area (merged into tests/screens.py)."""

from __future__ import annotations

from screen_env import ScreenEnv, open_session  # noqa: F401

SCREENS: dict[str, list] = {}
EXEMPT: set[str] = set()
MIN_SIZE: dict[str, tuple[int, int]] = {}
