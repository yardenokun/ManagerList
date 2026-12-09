"""Well-known local paths.

Everything here is pure string computation: no function touches the filesystem.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from researchmanager import APP_NAME


def _env_path(name: str, fallback: Path) -> Path:
    value = os.environ.get(name)
    return Path(value) if value else fallback


def user_home() -> Path:
    return _env_path("USERPROFILE", Path.home())


def local_app_dir() -> Path:
    """Per-Windows-user application data (settings, UI state, logs)."""
    return _env_path("LOCALAPPDATA", user_home() / "AppData" / "Local") / APP_NAME


def settings_file() -> Path:
    return local_app_dir() / "settings.yaml"


def ui_state_dir() -> Path:
    return local_app_dir() / "ui_state"


def logs_dir() -> Path:
    return local_app_dir() / "logs"


def default_workspace_dir() -> Path:
    """Suggested local folder for new workspaces.

    Documents/Desktop are frequently redirected into OneDrive, which is not a safe
    place for a live SQLite database, so the suggestion is %USERPROFILE%\\ResearchManager.
    """
    return user_home() / APP_NAME


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def resources_dir() -> Path:
    if is_frozen():
        return Path(getattr(sys, "_MEIPASS")) / "researchmanager" / "resources"  # noqa: B009
    return Path(__file__).resolve().parent / "resources"


def icons_dir() -> Path:
    return resources_dir() / "icons"


def fonts_dir() -> Path:
    return resources_dir() / "fonts"


def templates_dir() -> Path:
    return resources_dir() / "templates"
