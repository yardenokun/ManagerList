"""Reusable UI acceptance checks: Hebrew-only app text, RTL direction, clipping."""

from __future__ import annotations

import re

from PySide6.QtCore import Qt
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (
    QAbstractButton,
    QComboBox,
    QGroupBox,
    QLabel,
    QLineEdit,
    QListWidget,
    QMenu,
    QPlainTextEdit,
    QTableWidget,
    QTabWidget,
    QToolButton,
    QWidget,
)

from researchmanager.i18n import strip_isolates

# Latin tokens allowed inside Hebrew UI text (recognized acronyms, product/file names).
LATIN_ALLOWLIST = {
    "PDF", "XLSX", "CSV", "DOCX", "PPTX", "PNG", "HTML", "ZIP", "Excel", "Word", "PowerPoint", "Outlook",
    "Windows", "OneDrive", "Dropbox", "RFD", "RFC", "PRD", "BRD", "NDA", "RFI", "RFP", "RFQ", "PoC", "MVP",
    "LOI", "MOU", "MSA", "SOW", "SLA", "QA", "UAT", "CR", "WBS", "ROI", "KPI", "ID", "rmdb", "rmbak",
}
LATIN = re.compile(r"[A-Za-z][A-Za-z0-9]*")


def _in_ltr_island(widget: QWidget) -> bool:
    node: QWidget | None = widget
    while node is not None:
        if node.property("rm_ltr"):
            return True
        node = node.parentWidget()
    return False


def action_label(text: str) -> str:
    """Menu text without the platform shortcut hint (\tCtrl+Z: key names are platform-standard) or '&' mnemonics."""
    return text.split("\t", 1)[0].replace("&", "")


def collect_texts(root: QWidget) -> list[tuple[str, str]]:
    """App-owned visible text of *root* and its descendants (user data in table cells/edits is not included)."""
    out: list[tuple[str, str]] = []

    def add(where: str, text: str | None) -> None:
        if text:
            out.append((where, text))

    widgets = [root, *root.findChildren(QWidget)]
    for w in widgets:
        who = f"{type(w).__name__}[{w.objectName()}]"
        ltr = _in_ltr_island(w)
        if w.isWindow():
            add(f"{who}.windowTitle", w.windowTitle())
        for attr in ("toolTip", "statusTip", "whatsThis", "accessibleName", "accessibleDescription"):
            add(f"{who}.{attr}", getattr(w, attr)())
        if isinstance(w, QLabel) and not ltr:
            add(f"{who}.text", w.text())
        if isinstance(w, QAbstractButton):
            add(f"{who}.text", w.text())
        if isinstance(w, QGroupBox):
            add(f"{who}.title", w.title())
        if isinstance(w, (QLineEdit, QPlainTextEdit)):
            add(f"{who}.placeholder", w.placeholderText())
        if isinstance(w, QComboBox):
            for i in range(w.count()):
                add(f"{who}.item{i}", w.itemText(i))
        if isinstance(w, QTabWidget):
            for i in range(w.count()):
                add(f"{who}.tab{i}", w.tabText(i))
        if isinstance(w, QListWidget) and w.objectName() == "sidebar":
            for i in range(w.count()):
                add(f"{who}.item{i}", w.item(i).text())
                add(f"{who}.item{i}.tip", w.item(i).toolTip())
        if isinstance(w, QTableWidget):
            for c in range(w.columnCount()):
                item = w.horizontalHeaderItem(c)
                add(f"{who}.header{c}", item.text() if item else "")
        if isinstance(w, (QLineEdit,)):
            menu = w.createStandardContextMenu()
            for action in menu.actions():
                add(f"{who}.contextmenu", action_label(action.text()))
            menu.deleteLater()
        if isinstance(w, QMenu):
            for action in w.actions():
                add(f"{who}.action", action_label(action.text()))
    for action in root.findChildren(QAction):
        add(f"QAction[{action.objectName()}].text", action_label(action.text()))
        add(f"QAction[{action.objectName()}].tip", action_label(action.toolTip()))
    return out


def latin_violations(texts: list[tuple[str, str]]) -> list[tuple[str, str]]:
    bad = []
    for where, text in texts:
        # ltr()-isolated segments are dynamic technical values (paths, ids): intentionally Latin.
        plain = re.sub(r"\u2066.*?\u2069", "", text, flags=re.S)
        plain = re.sub(r"<[^>]+>", "", strip_isolates(plain))
        tokens = [t for t in LATIN.findall(plain) if t not in LATIN_ALLOWLIST]
        if tokens:
            bad.append((where, plain[:60]))
    return bad


def direction_violations(root: QWidget) -> list[str]:
    bad = []
    for w in [root, *root.findChildren(QWidget)]:
        if _in_ltr_island(w):
            continue
        if w.layoutDirection() != Qt.LayoutDirection.RightToLeft:
            bad.append(f"{type(w).__name__}[{w.objectName()}]")
    return bad


def clipped_widgets(root: QWidget) -> list[str]:
    """Visible buttons/labels that are narrower (or, when wrapped, shorter) than their content needs."""
    bad = []
    for w in root.findChildren(QWidget):
        if not w.isVisible():
            continue
        who = f"{type(w).__name__}[{w.objectName()}]"
        if isinstance(w, (QAbstractButton, QToolButton)):
            if w.text() and w.width() < w.sizeHint().width() - 1:
                bad.append(f"{who} '{w.text()[:20]}' w={w.width()} need={w.sizeHint().width()}")
        elif isinstance(w, QLabel) and w.text() and w.pixmap().isNull() and w.property("rm_clip_ok") is None:
            if w.wordWrap():
                need = w.heightForWidth(w.width())
                if need > 0 and w.height() < need - 1:
                    bad.append(f"{who} '{w.text()[:20]}' h={w.height()} need={need}")
            elif w.width() < w.sizeHint().width() - 1:
                bad.append(f"{who} '{w.text()[:20]}' w={w.width()} need={w.sizeHint().width()}")
    return bad
