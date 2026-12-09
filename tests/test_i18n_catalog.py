"""Hebrew catalog acceptance: every key referenced exists, values are Hebrew-only (plus an allowlist)."""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

from researchmanager import i18n
from researchmanager.errors import RMError
from researchmanager.i18n.he import STRINGS

PKG = Path(__file__).resolve().parent.parent / "researchmanager"

# Latin tokens that may legitimately appear inside Hebrew UI text (recognized acronyms, product/file names).
LATIN_ALLOWLIST = {
    "PDF", "XLSX", "CSV", "DOCX", "PPTX", "PNG", "HTML", "ZIP", "Excel", "Word", "PowerPoint", "Outlook",
    "Windows", "OneDrive", "Dropbox", "RFD", "RFC", "PRD", "BRD", "NDA", "RFI", "RFP", "RFQ", "PoC", "MVP",
    "LOI", "MOU", "MSA", "SOW", "SLA", "QA", "UAT", "CR", "WBS", "ROI", "KPI", "ID", "rmdb", "rmbak",
}
PLACEHOLDER = re.compile(r"\{[a-z_]+\}")


def literal_t_keys() -> set[tuple[str, str]]:
    found = set()
    for path in PKG.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                name = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
                if name == "t" and node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                    found.add((node.args[0].value, f"{path.name}:{node.lineno}"))
    return found


def test_every_literal_t_key_exists():
    missing = [(k, where) for k, where in literal_t_keys() if k not in STRINGS]
    assert not missing, missing


def test_error_codes_have_messages():
    pattern = re.compile(r"(?:WorkspaceError|RMError|ValidationError)\(\s*\"([a-z_]+)\"")
    codes = set()
    for path in PKG.rglob("*.py"):
        codes.update(pattern.findall(path.read_text(encoding="utf-8")))
    for cls in RMError.__subclasses__():
        codes.add(cls.code)
    codes -= {"invalid"}  # generic fallback used with explicit params only
    missing = sorted(c for c in codes if f"error.{c}" not in STRINGS)
    assert not missing, missing


def test_every_path_class_has_a_label():
    from researchmanager.services.pathsafety import PathClass

    assert [p for p in PathClass if p.i18n_key not in STRINGS] == []


@pytest.mark.parametrize("key", sorted(STRINGS))
def test_values_are_hebrew_without_stray_latin(key):
    value = PLACEHOLDER.sub("", STRINGS[key])
    for token in re.findall(r"[A-Za-z][A-Za-z0-9]*", value):
        assert token in LATIN_ALLOWLIST, f"{key}: unapproved Latin text {token!r}"
    assert STRINGS[key].strip(), key


def test_placeholders_are_well_formed_and_formattable():
    for key, value in STRINGS.items():
        names = re.findall(r"\{([^}]*)\}", value)
        assert all(re.fullmatch(r"[a-z_]+", n) for n in names), (key, names)
        value.format_map({n: "x" for n in names})


def test_missing_key_raises_in_strict_mode_and_is_not_english_otherwise(monkeypatch):
    with pytest.raises(KeyError):
        i18n.t("no.such.key")
    monkeypatch.delenv("RM_STRICT_I18N")
    assert i18n.t("no.such.key") == i18n.MISSING_TEXT
    assert not re.search(r"[A-Za-z]", i18n.MISSING_TEXT)


def test_format_helpers():
    from datetime import date, datetime

    assert i18n.fmt_date(date(2026, 3, 7)) == "07/03/2026"
    assert i18n.strip_isolates(i18n.fmt_datetime(datetime(2026, 3, 7, 14, 5))) == "07/03/2026 14:05"
    assert i18n.fmt_datetime(datetime(2026, 3, 7, 14, 5)).startswith(i18n.LRI)  # one LTR run in any container
    assert i18n.fmt_iso_date("2026-12-09") == "09/12/2026"
    assert i18n.fmt_pct(60) == "60%" and i18n.fmt_pct(None) == i18n.t("common.not_applicable")
    assert i18n.fmt_num(1234567) == "1,234,567"
    assert i18n.fmt_date(None) == i18n.t("common.no_date")
    assert i18n.fmt_bytes(2048) == "2.0 " + i18n.t("unit.KB")


def test_ltr_isolates_are_display_only():
    wrapped = i18n.ltr(r"C:\תיקייה\a.rmdb")
    assert wrapped.startswith(i18n.LRI) and wrapped.endswith(i18n.PDI)
    assert i18n.strip_isolates(wrapped) == r"C:\תיקייה\a.rmdb"
