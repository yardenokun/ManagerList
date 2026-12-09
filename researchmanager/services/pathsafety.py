"""Path classification and Windows name validation.

Design rule: classification of a *user-selected* path never performs I/O on that path.
Step 1 is purely lexical; step 2 asks Windows about the *drive letter's device mapping*
(QueryDosDeviceW / GetDriveTypeW on a root), which does not open or enumerate the target.
Remembered (recent) paths are never passed to this module at launcher startup.

All ctypes calls are isolated in ``_Win`` so tests can replace or guard them.
"""

from __future__ import annotations

import ctypes
import enum
import json
import os
import re
import sys
from collections.abc import Callable, Iterable
from dataclasses import dataclass

# Windows MAX_PATH with room for a terminating NUL; long-path support is not assumed.
MAX_PATH_LIMIT = 259
MAX_COMPONENT = 255

DRIVE_UNKNOWN, DRIVE_NO_ROOT_DIR, DRIVE_REMOVABLE, DRIVE_FIXED, DRIVE_REMOTE, DRIVE_CDROM, DRIVE_RAMDISK = range(7)


class PathClass(enum.Enum):
    LOCAL = "local"
    REMOVABLE = "removable"
    NETWORK = "network"
    SYNC = "sync"
    DEVICE = "device"
    RELATIVE = "relative"
    OPTICAL = "optical"
    MISSING_DRIVE = "missing_drive"
    INVALID = "invalid"
    UNKNOWN = "unknown"

    @property
    def usable_for_live_db(self) -> bool:
        return self in (PathClass.LOCAL, PathClass.REMOVABLE)

    @property
    def i18n_key(self) -> str:
        return f"pathclass.{self.value}"


@dataclass(frozen=True)
class Classification:
    path_class: PathClass
    detail: str = ""

    @property
    def ok(self) -> bool:
        return self.path_class.usable_for_live_db

    @property
    def error_code(self) -> str | None:
        """i18n error suffix (``error.<code>``) if this path is unusable for a live DB, else None."""
        return {
            PathClass.NETWORK: "unsafe_network",
            PathClass.SYNC: "unsafe_sync",
            PathClass.DEVICE: "unsafe_device",
            PathClass.RELATIVE: "relative_path",
            PathClass.OPTICAL: "optical",
            PathClass.MISSING_DRIVE: "drive_missing",
            PathClass.INVALID: "invalid_name",
            PathClass.UNKNOWN: "unsafe_device",
        }.get(self.path_class)


class _Win:
    """Thin ctypes wrapper. Replaced in tests."""

    def __init__(self) -> None:
        self._k32 = ctypes.WinDLL("kernel32", use_last_error=True) if sys.platform == "win32" else None

    def query_dos_device(self, device: str) -> str | None:
        if self._k32 is None:
            return None
        buf = ctypes.create_unicode_buffer(1024)
        n = self._k32.QueryDosDeviceW(device, buf, len(buf))
        if n == 0:
            return None
        return buf.value

    def drive_type(self, root: str) -> int:
        if self._k32 is None:
            return DRIVE_UNKNOWN
        return int(self._k32.GetDriveTypeW(root))


_win: _Win | None = None


def win() -> _Win:
    global _win
    if _win is None:
        _win = _Win()
    return _win


def set_win_for_tests(replacement: _Win | None) -> None:
    global _win
    _win = replacement


# ----------------------------------------------------------------------------- sync roots

_SYNC_NAME_RE = re.compile(r"^(onedrive(\b|\s|-|_|$)|dropbox$)", re.IGNORECASE)


def _read_registry_onedrive() -> list[str]:
    roots: list[str] = []
    if sys.platform != "win32":
        return roots
    try:
        import winreg

        base = r"Software\Microsoft\OneDrive\Accounts"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, base) as key:
            index = 0
            while True:
                try:
                    sub = winreg.EnumKey(key, index)
                except OSError:
                    break
                index += 1
                try:
                    with winreg.OpenKey(key, sub) as account:
                        value, _ = winreg.QueryValueEx(account, "UserFolder")
                        if isinstance(value, str) and value:
                            roots.append(value)
                except OSError:
                    continue
    except OSError:
        pass
    return roots


def _read_dropbox_roots() -> list[str]:
    roots: list[str] = []
    for var in ("LOCALAPPDATA", "APPDATA"):
        base = os.environ.get(var)
        if not base:
            continue
        info = os.path.join(base, "Dropbox", "info.json")
        try:
            with open(info, encoding="utf-8") as fh:  # our own app-data lookup, not a user path
                data = json.load(fh)
        except (OSError, ValueError):
            continue
        if isinstance(data, dict):
            for account in data.values():
                if isinstance(account, dict) and isinstance(account.get("path"), str):
                    roots.append(account["path"])
    return roots


def known_sync_roots() -> list[str]:
    roots: list[str] = []
    for var in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
        value = os.environ.get(var)
        if value:
            roots.append(value)
    roots.extend(_read_registry_onedrive())
    roots.extend(_read_dropbox_roots())
    seen: set[str] = set()
    result: list[str] = []
    for r in roots:
        key = _norm(r)
        if key not in seen:
            seen.add(key)
            result.append(r)
    return result


# ----------------------------------------------------------------------------- lexical helpers


def _norm(path: str) -> str:
    return os.path.normcase(os.path.normpath(path)).rstrip("\\/")


def _is_under(path: str, root: str) -> bool:
    p, r = _norm(path), _norm(root)
    return p == r or p.startswith(r + "\\")


def _drive_of(path: str) -> str | None:
    if len(path) >= 2 and path[1] == ":" and path[0].isalpha():
        return path[0].upper()
    return None


def classify_lexical(path: str, sync_roots: Iterable[str] | None = None) -> Classification | None:
    """Pure string classification. Returns None when the answer needs a drive-letter lookup."""
    if not path or not path.strip():
        return Classification(PathClass.INVALID, "empty")
    p = path.strip()
    if "\x00" in p:
        return Classification(PathClass.INVALID, "nul")
    if p.startswith("\\\\?\\UNC\\") or p.startswith("//?/UNC/"):
        return Classification(PathClass.NETWORK, "extended UNC")
    if p.startswith("\\\\.\\") or p.startswith("//./"):
        return Classification(PathClass.DEVICE, "device namespace")
    if p.startswith("\\\\?\\") or p.startswith("//?/"):
        inner = p[4:]
        if _drive_of(inner) is None:
            return Classification(PathClass.DEVICE, "extended non-drive path")
        p = inner  # \\?\C:\... -> classify the drive path
    if p.startswith("\\\\") or p.startswith("//"):
        return Classification(PathClass.NETWORK, "UNC")
    if _drive_of(p) is None:
        return Classification(PathClass.RELATIVE, "no drive letter")
    if len(p) < 3 or p[2] not in ("\\", "/"):
        return Classification(PathClass.RELATIVE, "drive-relative")
    roots = list(sync_roots) if sync_roots is not None else known_sync_roots()
    for root in roots:
        if _is_under(p, root):
            return Classification(PathClass.SYNC, f"under sync root {os.path.basename(root)}")
    for part in re.split(r"[\\/]+", p)[1:]:
        if _SYNC_NAME_RE.match(part):
            return Classification(PathClass.SYNC, f"component '{part}'")
    return None


_NETWORK_DEVICE_PREFIXES = (
    "\\device\\lanmanredirector",
    "\\device\\mup",
    "\\device\\webdavredirector",
    "\\device\\mrxsmb",
)


def classify_drive_letter(letter: str, _depth: int = 0) -> Classification:
    """Classify a drive letter via QueryDosDeviceW/GetDriveTypeW (no I/O on any path)."""
    target = win().query_dos_device(f"{letter}:")
    if target is None:
        return Classification(PathClass.MISSING_DRIVE, letter)
    low = target.lower()
    if low.startswith(_NETWORK_DEVICE_PREFIXES) or ";" in target.split("\\")[-1] or low.startswith("\\device\\;"):
        return Classification(PathClass.NETWORK, "mapped network drive")
    if low.startswith("\\??\\"):
        # subst drive: classify the substituted target
        substituted = target[4:]
        if _depth < 4:
            lexical = classify_lexical(substituted)
            if lexical is not None:
                return lexical
            inner = _drive_of(substituted)
            if inner:
                return classify_drive_letter(inner, _depth + 1)
        return Classification(PathClass.UNKNOWN, "subst")
    dtype = win().drive_type(f"{letter}:\\")
    if dtype == DRIVE_REMOTE:
        return Classification(PathClass.NETWORK, "remote drive")
    if dtype == DRIVE_CDROM:
        return Classification(PathClass.OPTICAL, "cdrom")
    if dtype == DRIVE_REMOVABLE:
        return Classification(PathClass.REMOVABLE, "removable")
    if dtype in (DRIVE_FIXED, DRIVE_RAMDISK):
        return Classification(PathClass.LOCAL, "fixed")
    if dtype == DRIVE_NO_ROOT_DIR:
        return Classification(PathClass.MISSING_DRIVE, letter)
    return Classification(PathClass.UNKNOWN, f"drive type {dtype}")


def classify_path(path: str, sync_roots: Iterable[str] | None = None) -> Classification:
    """Classify a user-selected path without touching it."""
    lexical = classify_lexical(path, sync_roots)
    if lexical is not None:
        return lexical
    p = path.strip()
    if p.startswith("\\\\?\\") or p.startswith("//?/"):
        p = p[4:]
    letter = _drive_of(p)
    assert letter is not None  # noqa: S101 - guaranteed by classify_lexical
    return classify_drive_letter(letter)


# ----------------------------------------------------------------------------- Windows names

_RESERVED = {
    "CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$",
    *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10)),
    "COM\u00b9", "COM\u00b2", "COM\u00b3", "LPT\u00b9", "LPT\u00b2", "LPT\u00b3",
}
_INVALID_CHARS = set('<>:"/\\|?*') | {chr(i) for i in range(32)}


def name_problem(name: str) -> str | None:
    """Return a short English problem code for an invalid single path component, else None."""
    if not name or not name.strip():
        return "empty"
    if name in (".", ".."):
        return "dot"
    if any(ch in _INVALID_CHARS for ch in name):
        return "invalid_char"
    if name.endswith((" ", ".")):
        return "trailing_dot_or_space"
    if len(name) > MAX_COMPONENT:
        return "too_long"
    stem = name.split(".", 1)[0].rstrip(" ").upper()
    if stem in _RESERVED:
        return "reserved"
    return None


def is_valid_component(name: str) -> bool:
    return name_problem(name) is None


def length_problem(full_path: str, limit: int = MAX_PATH_LIMIT) -> int | None:
    """Return the length if it exceeds *limit* (long paths are not assumed supported), else None."""
    return len(full_path) if len(full_path) > limit else None


def safe_file_stem(name: str) -> str:
    """Turn a free-text workspace name into a valid single file-name stem (Hebrew preserved)."""
    cleaned = "".join("_" if ch in _INVALID_CHARS else ch for ch in name).strip().rstrip(".")
    cleaned = re.sub(r"\s+", " ", cleaned)
    if not cleaned:
        return "workspace"
    if name_problem(cleaned) == "reserved":
        cleaned = f"_{cleaned}"
    return cleaned[:120]


def real_path_checks_after_explicit_open(
    path: str, resolver: Callable[[str], str] | None = None
) -> Classification | None:
    """Re-classify the *final* path (junction/symlink targets) of an explicitly authorized path.

    Must only be called from an I/O worker after an explicit Create/Open selection. Returns a
    non-OK classification if the real location is network/sync, else None.
    """
    resolve = resolver or os.path.realpath
    try:
        final = resolve(path)
    except OSError:
        return None
    if os.path.normcase(final) == os.path.normcase(path):
        return None
    result = classify_path(final)
    return None if result.ok else result
