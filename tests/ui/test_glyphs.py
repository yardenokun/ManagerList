"""No text of the program may need a glyph that Segoe UI does not have.

Why: on Windows the first text layout of a character that the application font (Segoe UI) lacks makes Qt search the
fallback fonts of the whole machine. Measured: about 0.5 s and 57 MB of working set, once per process, at the first
window (up to 2 s with a CPU throttled to emulate an old PC; the offscreen platform of these tests does not show it). The
characters that did it here were the small triangle U+25BE that marked the menu buttons and the isolates
U+2066-U+2069 that `widgets.ltr()` put around every path and every number of a task row (the word joiner U+2060
costs the same and is forbidden too). Replacing only one of them moves the stall to the next screen that shows
another, so none may come back: menu buttons end with `widgets.MENU_MARK`, and `ltr()` / `folders._ltr()` wrap with
an embedding (U+202A, U+202C) padded with U+200F.

A character of the user's own text (an emoji, a Chinese name) can still pay the search once: that cannot be avoided.
The stripping regexes may name the characters, and `probe.py` (shown from a menu only) keeps its own isolates.
"""

import ast
import unicodedata
from pathlib import Path

import pytest
from PySide6.QtGui import QFont, QRawFont

import manager_ist
from manager_ist.ui import widgets

PACKAGE = Path(manager_ist.__file__).resolve().parent
FORBIDDEN = {0x25BE, 0x2060, *range(0x2066, 0x206A)}
EXEMPT_FILES = {"probe.py"}
REGEX_FUNCTIONS = {"compile", "sub", "subn", "search", "match", "fullmatch", "findall", "finditer", "split"}


def found_in(source: str) -> list[tuple[int, list[str]]]:
    """(line, code points) of every string in `source` that holds a forbidden character, however it is written
    (typed, \\u escape, \\N{name}); the pattern argument of a `re.` call is not counted."""
    tree = ast.parse(source)
    patterns = {
        id(call.args[0])
        for call in ast.walk(tree)
        if isinstance(call, ast.Call)
        and isinstance(call.func, ast.Attribute)
        and isinstance(call.func.value, ast.Name)
        and call.func.value.id == "re"
        and call.func.attr in REGEX_FUNCTIONS
        and call.args
    }
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in patterns:
            bad = sorted({f"U+{ord(c):04X}" for c in node.value if ord(c) in FORBIDDEN})
            if bad:
                found.append((node.lineno, bad))
    return found


def test_no_string_of_the_program_holds_a_glyph_that_segoe_ui_lacks():
    sources = [p for p in sorted(PACKAGE.rglob("*.py")) if p.name not in EXEMPT_FILES]
    assert len(sources) > 20 and PACKAGE / "ui" / "widgets.py" in sources and PACKAGE / "folders.py" in sources
    hits = {p.relative_to(PACKAGE).as_posix(): found_in(p.read_text(encoding="utf-8")) for p in sources}
    assert {name: found for name, found in hits.items() if found} == {}


def test_the_scan_sees_a_character_typed_escaped_or_named_and_lets_a_stripping_regex_through():
    typed = f'label = "{chr(0x25BE)}"'  # the character itself
    escaped = f"label = {chr(0x2066)!r}"  # repr() writes it as an escape sequence
    named = 'label = f"{x}\\N{LEFT-TO-RIGHT ISOLATE}"'
    joiner = f'label = "a{chr(0x2060)}b"'
    assert found_in(typed) == [(1, ["U+25BE"])] and found_in(escaped) == [(1, ["U+2066"])]
    assert found_in(named) == [(1, ["U+2066"])] and found_in(joiner) == [(1, ["U+2060"])]
    assert found_in(f"x = 1\nlabel = ('a', '{chr(0x2069)}')") == [(2, ["U+2069"])]
    regex = f'import re\nA = re.compile("[{chr(0x2066)}-{chr(0x2069)}]")\nB = re.sub("{chr(0x2067)}", "", t)'
    assert found_in(regex) == []
    assert found_in(f'print("{chr(0x2067)}")') == [(1, ["U+2067"])]  # only a pattern of `re` is allowed through


def segoe_ui():
    font = QRawFont.fromFont(QFont("Segoe UI", 10))
    if font.familyName() != "Segoe UI":
        pytest.skip("Segoe UI is not installed on this machine")
    return font


def test_every_symbol_a_screen_can_show_is_in_segoe_ui(qapp):
    """Any new bullet, arrow or check mark must be a glyph Segoe UI has, or it brings the font search back.
    excel.py writes cells (not a screen) and formats.py holds name samples with lone surrogates."""
    font = segoe_ui()
    symbols = set()
    for path in sorted(PACKAGE.rglob("*.py")):
        if path.name in EXEMPT_FILES | {"excel.py", "formats.py"}:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                symbols |= {
                    c for c in node.value
                    if ord(c) > 127 and not 0x590 <= ord(c) <= 0x5FF and unicodedata.category(c) not in ("Cf", "Cc")
                }  # fmt: skip
    assert len(symbols) >= 6 and widgets.MENU_MARK in symbols  # the scan sees them
    assert [f"U+{ord(c):04X}" for c in sorted(symbols) if not font.supportsCharacter(ord(c))] == []


def test_the_wrapper_and_the_menu_mark_use_only_characters_segoe_ui_has(qapp):
    font = segoe_ui()
    used = set(widgets.MENU_MARK + widgets.ltr("x") + widgets.path_text("a\\b"))
    assert [f"U+{ord(c):04X}" for c in sorted(used) if not font.supportsCharacter(ord(c))] == []
    assert ord(widgets.MENU_MARK) not in FORBIDDEN
