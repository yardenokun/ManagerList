"""File logging with path redaction.

The windowed (no console) build has ``sys.stderr is None``, so no stream handler is installed.
Paths and workspace names can themselves be confidential: log lines carry only a short hash.
"""

from __future__ import annotations

import faulthandler
import hashlib
import logging
import logging.handlers
import re
import sys
from pathlib import Path

from researchmanager import app_paths

_PATH_RE = re.compile(r"(?:[A-Za-z]:[\\/]|\\\\)[^\s\"'<>|*?]*")
_fault_file = None


def redact_path(value: object) -> str:
    digest = hashlib.sha1(str(value).encode("utf-8", "replace"), usedforsecurity=False).hexdigest()[:8]  # noqa: S324
    return f"<path:{digest}>"


class RedactingFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # noqa: S110 - an error handler must not raise
            return True
        record.msg = _PATH_RE.sub(lambda m: redact_path(m.group(0)), message)
        record.args = None
        return True


def setup_logging(log_dir: Path | None = None) -> Path | None:
    """Install a rotating file handler. Returns the log file path, or None if it cannot be written."""
    global _fault_file
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    for handler in list(root.handlers):
        if getattr(handler, "_rm_handler", False):
            root.removeHandler(handler)
    directory = log_dir or app_paths.logs_dir()
    try:
        directory.mkdir(parents=True, exist_ok=True)
        log_file = directory / "researchmanager.log"
        handler = logging.handlers.RotatingFileHandler(
            log_file, maxBytes=512_000, backupCount=3, encoding="utf-8"
        )
    except OSError:
        return None
    handler._rm_handler = True  # type: ignore[attr-defined]
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    handler.addFilter(RedactingFilter())
    root.addHandler(handler)
    try:
        _fault_file = open(directory / "faulthandler.log", "a", encoding="utf-8")  # noqa: SIM115
        faulthandler.enable(_fault_file)
    except OSError:
        pass
    return log_file


def install_excepthook(on_error=None) -> None:
    """Log uncaught exceptions; optionally notify the UI (which shows a Hebrew dialog)."""
    log = logging.getLogger("researchmanager.uncaught")

    def hook(exc_type, exc, tb):
        log.error("uncaught exception", exc_info=(exc_type, exc, tb))
        if on_error is not None:
            try:
                on_error(exc)
            except Exception:  # noqa: S110 - an error handler must not raise
                pass
        elif sys.__excepthook__ is not None and sys.stderr is not None:
            sys.__excepthook__(exc_type, exc, tb)

    sys.excepthook = hook
