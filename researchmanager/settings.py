"""Per-Windows-user settings in %LOCALAPPDATA%\\ResearchManager\\settings.yaml.

IMPORTANT (spec section 4): remembered workspace paths are *inert strings*.
Nothing in this module may stat, resolve, open, enumerate or otherwise probe a remembered path.
Only the settings file itself (our own local file) is read and written.
tests/test_static_bans.py enforces the banned API list for this module and the launcher.
"""

from __future__ import annotations

import getpass
import logging
import os
import tempfile
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import yaml

from researchmanager import app_paths
from researchmanager.errors import RMError

log = logging.getLogger(__name__)

SETTINGS_VERSION = 1
MAX_RECENTS = 20
DIR_KINDS = ("workspace", "backup", "restore", "import", "export")


@dataclass
class RecentWorkspace:
    name: str
    path: str
    last_opened: str  # UTC ISO timestamp
    workspace_uid: str = ""


@dataclass
class Settings:
    version: int = SETTINGS_VERSION
    theme: str = "light"
    actor_label: str = ""
    recents: list[RecentWorkspace] = field(default_factory=list)
    last_dirs: dict[str, str] = field(default_factory=dict)
    window: dict[str, object] = field(default_factory=dict)
    recovered_from_corruption: bool = False

    def effective_actor(self) -> str:
        if self.actor_label.strip():
            return self.actor_label.strip()
        try:
            return getpass.getuser()
        except Exception:  # noqa: BLE001
            return "user"


def _now_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _str(value: object, default: str = "") -> str:
    return value if isinstance(value, str) else default


def _parse(data: object) -> Settings:
    s = Settings()
    if not isinstance(data, dict):
        raise ValueError("settings root must be a mapping")
    s.theme = _str(data.get("theme"), "light") if data.get("theme") in ("light", "dark") else "light"
    s.actor_label = _str(data.get("actor_label"))
    recents = data.get("recents")
    if isinstance(recents, list):
        for item in recents[:MAX_RECENTS]:
            if not isinstance(item, dict):
                continue
            path = _str(item.get("path"))
            if not path:
                continue
            s.recents.append(
                RecentWorkspace(
                    name=_str(item.get("name")) or path,
                    path=path,
                    last_opened=_str(item.get("last_opened")),
                    workspace_uid=_str(item.get("workspace_uid")),
                )
            )
    dirs = data.get("last_dirs")
    if isinstance(dirs, dict):
        for kind, value in dirs.items():
            if kind in DIR_KINDS and isinstance(value, str) and value:
                s.last_dirs[kind] = value
    window = data.get("window")
    if isinstance(window, dict):
        s.window = {k: v for k, v in window.items() if isinstance(k, str) and isinstance(v, (int, float, str, bool))}
    return s


def _to_dict(s: Settings) -> dict:
    return {
        "version": SETTINGS_VERSION,
        "theme": s.theme,
        "actor_label": s.actor_label,
        "recents": [
            {"name": r.name, "path": r.path, "last_opened": r.last_opened, "workspace_uid": r.workspace_uid}
            for r in s.recents
        ],
        "last_dirs": dict(s.last_dirs),
        "window": dict(s.window),
    }


def atomic_write_text(target: Path, text: str) -> None:
    """Write *text* to *target* atomically (temp file in same directory, fsync, os.replace)."""
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=target.name + ".", suffix=".tmp", dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, target)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def load(path: Path | None = None) -> Settings:
    """Load settings. A missing file yields defaults; a corrupt file is moved aside."""
    target = path or app_paths.settings_file()
    try:
        raw = target.read_text(encoding="utf-8")
    except FileNotFoundError:
        return Settings()
    except OSError:
        log.exception("cannot read settings")
        return Settings()
    try:
        return _parse(yaml.safe_load(raw))
    except (yaml.YAMLError, ValueError, UnicodeError):
        log.error("settings file is corrupt; moving it aside")
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        try:
            os.replace(target, target.with_name(f"{target.name}.corrupt-{stamp}"))
        except OSError:
            pass
        s = Settings()
        s.recovered_from_corruption = True
        return s


def save(s: Settings, path: Path | None = None) -> None:
    target = path or app_paths.settings_file()
    text = yaml.safe_dump(_to_dict(s), allow_unicode=True, sort_keys=False, default_flow_style=False)
    try:
        atomic_write_text(target, text)
    except OSError as exc:
        raise RMError("settings_write", detail=str(exc)) from exc


def _same_path(a: str, b: str) -> bool:
    # Lexical comparison only; no filesystem access.
    return os.path.normcase(os.path.normpath(a)) == os.path.normcase(os.path.normpath(b))


def add_recent(s: Settings, *, name: str, path: str, workspace_uid: str = "") -> None:
    """Record an explicit, successful open. Moves an existing entry to the front."""
    normalized = os.path.normpath(path)  # lexical only
    s.recents = [r for r in s.recents if not _same_path(r.path, normalized)]
    s.recents.insert(0, RecentWorkspace(name=name, path=normalized, last_opened=_now_iso(), workspace_uid=workspace_uid))
    del s.recents[MAX_RECENTS:]


def remove_recent(s: Settings, path: str) -> None:
    s.recents = [r for r in s.recents if not _same_path(r.path, path)]


def clear_history(s: Settings) -> None:
    """Forget recents, remembered directories and window state. Touches no target."""
    s.recents.clear()
    s.last_dirs.clear()
    s.window.clear()


def remember_dir(s: Settings, kind: str, directory: str) -> None:
    if kind in DIR_KINDS and directory:
        s.last_dirs[kind] = os.path.normpath(directory)
