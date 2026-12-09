"""Hebrew strings for Qt-owned UI text that qtbase_he.qm does not translate.

Found empirically (tests/test_qt_gap_translations.py probes the catalog): standard button texts and the
message-box details toggle. Everything else comes from Qt's own ``qtbase_he.qm``.
"""

from __future__ import annotations

from PySide6.QtCore import QTranslator

GAPS: dict[tuple[str, str], str] = {
    ("QPlatformTheme", "Yes"): "כן",
    ("QPlatformTheme", "&Yes"): "&כן",
    ("QPlatformTheme", "No"): "לא",
    ("QPlatformTheme", "&No"): "&לא",
    ("QPlatformTheme", "Don't Save"): "אל תשמור",
    ("QPlatformTheme", "No to &All"): "לא ל&הכול",
    ("QPlatformTheme", "Show Details..."): "הצג פרטים…",
    ("QPlatformTheme", "Hide Details..."): "הסתר פרטים…",
    ("QDialogButtonBox", "Cancel"): "ביטול",
    ("QDialogButtonBox", "Show Details..."): "הצג פרטים…",
    ("QDialogButtonBox", "Hide Details..."): "הסתר פרטים…",
    ("QMessageBox", "Show Details..."): "הצג פרטים…",
    ("QMessageBox", "Hide Details..."): "הסתר פרטים…",
    ("QCalendarWidget", "Week Number"): "מספר שבוע",
}


class HebrewGapTranslator(QTranslator):
    def translate(self, context, source_text, disambiguation=None, n=-1):  # noqa: D102 - Qt override
        # None means "not found" (Qt then asks the next translator). An empty string would be taken as a
        # successful translation to "" and blank out every Qt string, so never return "" here.
        return GAPS.get((context, source_text))

    def isEmpty(self):  # noqa: N802, D102 - Qt override
        return False
