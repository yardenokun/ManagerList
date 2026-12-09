"""Single-writer guard for a workspace database (local writers only).

A byte-range lock on ``<db>-lock`` (msvcrt) is held while a workspace is open read-write.
The OS releases the lock if the process dies, so there are no stale locks to clean up.
This guards concurrent *local* writers; it is not a mechanism for sharing a database over a network.
"""

from __future__ import annotations

import contextlib
import json
import os
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

from researchmanager import LOCK_SUFFIX, __version__

if sys.platform == "win32":
    import msvcrt
else:  # pragma: no cover - the product targets Windows; keep imports working elsewhere
    msvcrt = None

_LOCK_OFFSET = 1 << 30  # locked byte lives far beyond the readable info header


class LockHeld(Exception):
    """Another writer currently holds this workspace."""


class LockUnavailable(Exception):
    """The lock file cannot be created/opened (folder not writable, drive unavailable...)."""


def lock_path(db_path: str | Path) -> str:
    return str(db_path) + LOCK_SUFFIX


def _try_lock(fd: int) -> bool:
    if msvcrt is None:
        return True
    os.lseek(fd, _LOCK_OFFSET, os.SEEK_SET)
    try:
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
    except OSError:
        return False
    return True


def _unlock(fd: int) -> None:
    if msvcrt is None:
        return
    os.lseek(fd, _LOCK_OFFSET, os.SEEK_SET)
    with contextlib.suppress(OSError):
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)


class WorkspaceLock:
    def __init__(self, db_path: str | Path) -> None:
        self.path = lock_path(db_path)
        self._fd: int | None = None

    @property
    def held(self) -> bool:
        return self._fd is not None

    def acquire(self, *, attempts: int = 3, delay: float = 0.05) -> None:
        try:
            fd = os.open(self.path, os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0))
        except OSError as exc:
            raise LockUnavailable(str(exc)) from exc
        for attempt in range(attempts):
            if _try_lock(fd):
                break
            if attempt + 1 < attempts:
                time.sleep(delay)
        else:
            os.close(fd)
            raise LockHeld(self.path)
        self._fd = fd
        info = json.dumps(
            {"pid": os.getpid(), "app_version": __version__, "opened_at": datetime.now(UTC).isoformat()}
        ).encode()
        with contextlib.suppress(OSError):
            os.lseek(fd, 0, os.SEEK_SET)
            os.write(fd, info)

    def release(self) -> None:
        if self._fd is None:
            return
        fd, self._fd = self._fd, None
        _unlock(fd)
        os.close(fd)
        # Removal fails harmlessly if another process already holds a handle to the file.
        with contextlib.suppress(OSError):
            os.unlink(self.path)

    def __enter__(self) -> WorkspaceLock:
        self.acquire()
        return self

    def __exit__(self, *exc: object) -> None:
        self.release()


def peek_lock(db_path: str | Path) -> str:
    """Non-creating check: 'free', 'held' or 'unknown'. Never creates the lock file."""
    path = lock_path(db_path)
    if not os.path.lexists(path):
        return "free"
    try:
        fd = os.open(path, os.O_RDWR | getattr(os, "O_BINARY", 0))
    except FileNotFoundError:
        return "free"
    except OSError:
        return "unknown"
    try:
        if _try_lock(fd):
            _unlock(fd)
            return "free"
        return "held"
    finally:
        os.close(fd)
