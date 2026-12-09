"""Text and number hygiene shared by the workflow builder, the validator and the template importer.

Qt-free, no I/O. Everything the builder (``workflow_defs``) will store and everything the importer
(``workflow_io``) will accept goes through the SAME predicates defined here, so that "stored by the builder" implies
"exported and imported again without a refusal" by construction.

* ``is_blank`` / ``strip_invisible`` / ``name_key``: a name made only of invisible characters (zero-width and
  direction marks, byte-order marks, filler characters, lone combining marks) is empty to the eye and is treated as
  empty; the key used for "names are unique among live items" ignores such marks as well as case, niqqud and final
  letters, so ``"ניסוי"`` and ``"ניסוי\\u200f"`` are the same name.
* ``looks_like_resource``: text that looks like a file path, a UNC path or a URL. A workflow template never carries
  resources (they belong to the resource model, spec section 18); nothing here ever opens, resolves or checks one.
* ``positive_finite``: the only way a step weight is converted to ``float`` (a huge Python int raises
  ``OverflowError`` in ``float()``/``math.isfinite``; here it is simply "not acceptable").
* ``display_text``: bounded, single-line text that is safe to show inside an error message.
"""

from __future__ import annotations

import math
import re
import unicodedata

from researchmanager.core import store

__all__ = [
    "display_text",
    "is_blank",
    "looks_like_resource",
    "name_key",
    "positive_finite",
    "strip_invisible",
]

# Characters that take up no room (or only blank room) when they are all there is to a text.
_BLANK_CATEGORIES = frozenset({"Cc", "Cf", "Zs", "Zl", "Zp", "Mn", "Me"})
# Letters/symbols that render as blank: Hangul fillers, half-width Hangul filler, Braille blank.
_BLANK_FILLERS = frozenset("\u115f\u1160\u3164\uffa0\u2800")

_RESOURCE = re.compile(
    r"(?<![A-Za-z0-9])[A-Za-z]:[\\/]"  # drive path C:\ or c:/ - also glued to Hebrew text or after a colon
    r"|\\\\[^\s\\]"  # UNC \\server and device paths \\?\C:\
    r"|(?:^|[\s\"'(\[<=:])//[^\s/]"  # UNC written with forward slashes: //server/share
    r"|(?<![A-Za-z0-9+.\-])[A-Za-z][A-Za-z0-9+.\-]{1,30}://"  # URL: scheme://
    r"|(?:^|[\\/])\.\.(?:[\\/]|$)"  # parent traversal
    r"|^(?:file|javascript|data|vbscript):"  # schemes that carry no //
    r"|^/[^\s/]+/",  # absolute posix-style path
    re.IGNORECASE | re.MULTILINE,  # every line of a long text is judged on its own
)


def is_blank(text: str) -> bool:
    """True when ``text`` is empty or consists only of whitespace and invisible characters."""
    return all(
        ch.isspace() or ch in _BLANK_FILLERS or unicodedata.category(ch) in _BLANK_CATEGORIES for ch in text
    )


def strip_invisible(text: str) -> str:
    """``text`` without format characters (zero-width / direction marks, BOM, soft hyphen) and blank fillers."""
    return "".join(ch for ch in text if ch not in _BLANK_FILLERS and unicodedata.category(ch) != "Cf")


def name_key(text: str | None) -> str:
    """Uniqueness/ordering key of a name: ``store.norm`` of the text without invisible format characters."""
    return store.norm(strip_invisible(text or ""))


def looks_like_resource(text: str) -> bool:
    """True when the text looks like a file path, a UNC path or a URL (also in its compatibility-normalized form).

    The second pass (NFKC) catches full-width look-alikes of ``:`` ``/`` ``\\`` that Windows may map to the real
    separators. It is a heuristic with known false positives (``"A:/B"`` reads as a drive path): the rule is applied
    identically by the builder and the importer, which is what keeps export and import consistent.
    """
    if _RESOURCE.search(text):
        return True
    return not text.isascii() and _RESOURCE.search(unicodedata.normalize("NFKC", text)) is not None


def positive_finite(value: object) -> float | None:
    """``value`` as a float when it is a real ``int``/``float`` (not bool) that is finite and > 0, else ``None``.

    Never raises: an int outside the float range (``10**400``) is "not acceptable", like NaN or infinity.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if math.isfinite(number) and number > 0 else None


def display_text(text: str, limit: int) -> str:
    """At most ``limit`` characters of ``text`` for an error message: control, format and line-separator
    characters become U+FFFD and a longer text is cut with an ellipsis. Text from a file is never echoed whole."""
    head = text[: limit + 1]
    cleaned = "".join(
        "\ufffd" if unicodedata.category(ch)[0] == "C" or unicodedata.category(ch) in ("Zl", "Zp") else ch
        for ch in head
    )
    return cleaned if len(cleaned) <= limit else cleaned[: limit - 1] + "\u2026"
