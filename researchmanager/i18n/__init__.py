"""Hebrew string catalog access and locale-aware formatting.

All user-visible, application-controlled text must come from ``t(key)``.
A missing key never falls back to English: in strict mode (tests/dev) it raises,
otherwise it is logged and a neutral Hebrew placeholder is shown.
"""

from __future__ import annotations

import logging
import os
from datetime import date, datetime

from researchmanager.i18n.he import STRINGS

log = logging.getLogger(__name__)

LRI = "⁦"  # LEFT-TO-RIGHT ISOLATE
RLI = "⁧"
FSI = "⁨"
PDI = "⁩"  # POP DIRECTIONAL ISOLATE
_ISOLATES = (LRI, RLI, FSI, PDI)

MISSING_TEXT = "טקסט חסר"


def strict_mode() -> bool:
    return os.environ.get("RM_STRICT_I18N") == "1"


def t(key: str, **params: object) -> str:
    """Return the Hebrew text for *key*, formatted with *params*."""
    try:
        template = STRINGS[key]
    except KeyError:
        if strict_mode():
            raise
        log.error("missing i18n key: %s", key)
        return MISSING_TEXT
    if not params:
        return template
    return template.format_map(params)


def has_key(key: str) -> bool:
    return key in STRINGS


def ltr(text: object) -> str:
    """Wrap a value (path, id, email, unit, equation) in an LTR isolate for display only.

    Never store, copy or export the wrapped string.
    """
    return f"{LRI}{text}{PDI}"


def strip_isolates(text: str) -> str:
    for ch in _ISOLATES:
        text = text.replace(ch, "")
    return text


def fmt_date(value: date | datetime | None) -> str:
    if value is None:
        return t("common.no_date")
    return value.strftime("%d/%m/%Y")


def fmt_datetime(value: datetime | None) -> str:
    """dd/MM/yyyy HH:mm as one LTR run, so date-then-time reads the same in every container (display only)."""
    if value is None:
        return t("common.no_date")
    return ltr(value.strftime("%d/%m/%Y %H:%M"))


def fmt_iso_datetime(iso: str | None) -> str:
    """Format a stored UTC ISO timestamp in local time."""
    if not iso:
        return t("common.no_date")
    try:
        dt = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    except ValueError:
        return iso
    if dt.tzinfo is not None:
        dt = dt.astimezone()
    return fmt_datetime(dt)


def fmt_iso_date(iso: str | None) -> str:
    if not iso:
        return t("common.no_date")
    try:
        return fmt_date(date.fromisoformat(iso[:10]))
    except ValueError:
        return iso


def fmt_pct(value: float | None, decimals: int = 0) -> str:
    if value is None:
        return t("common.not_applicable")
    return f"{value:.{decimals}f}%"


def fmt_num(value: float | int | None, decimals: int = 0) -> str:
    if value is None:
        return t("common.not_applicable")
    if decimals == 0:
        return f"{round(value):,}"
    return f"{value:,.{decimals}f}"


def fmt_bytes(size: int | None) -> str:
    if size is None:
        return t("common.not_applicable")
    units = ["bytes", "KB", "MB", "GB", "TB"]
    value = float(size)
    for unit_key in units:
        if value < 1024 or unit_key == units[-1]:
            unit = t(f"unit.{unit_key}")
            return f"{value:.0f} {unit}" if unit_key == "bytes" else f"{value:.1f} {unit}"
        value /= 1024
    return str(size)
