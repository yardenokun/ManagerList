"""Design tokens and light/dark stylesheets (local only; no gradients, no animation).

Spacing 4/8/12/16/24, card radius 6-12 px, body 14 px, headings 20 px, KPI 28 px.
Semantic colours are always paired with text or icons by the screens that use them.
"""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication

from researchmanager import app_paths


@dataclass(frozen=True)
class Theme:
    name: str
    bg: str
    surface: str
    surface_alt: str
    border: str
    text: str
    muted: str
    accent: str
    accent_hover: str
    accent_text: str
    accent_soft: str
    success: str
    warning: str
    danger: str
    info: str
    banner_bg: str
    banner_text: str
    selection: str
    selection_text: str


LIGHT = Theme(
    name="light",
    bg="#F4F5FA",
    surface="#FFFFFF",
    surface_alt="#ECEEF6",
    border="#D3D7E3",
    text="#1B1F2A",
    muted="#555E72",
    accent="#4338CA",
    accent_hover="#3730A3",
    accent_text="#FFFFFF",
    accent_soft="#E4E6FB",
    success="#18794E",
    warning="#9A5B00",
    danger="#B42318",
    info="#175CD3",
    banner_bg="#FFF4D6",
    banner_text="#5C3D00",
    selection="#DADDFB",
    selection_text="#1B1F2A",
)

DARK = Theme(
    name="dark",
    bg="#12141B",
    surface="#1C1F28",
    surface_alt="#252936",
    border="#363B4B",
    text="#E9ECF3",
    muted="#A5ADBF",
    accent="#9AA3FF",
    accent_hover="#B5BBFF",
    accent_text="#10122B",
    accent_soft="#2B2F52",
    success="#4CC38A",
    warning="#F2B24C",
    danger="#FF8A7F",
    info="#7DB2FF",
    banner_bg="#3B2F12",
    banner_text="#FFE3A3",
    selection="#33396B",
    selection_text="#FFFFFF",
)

THEMES = {"light": LIGHT, "dark": DARK}
_current: Theme = LIGHT


def current() -> Theme:
    return _current


def _arrow_rules(th: Theme) -> str:
    """Borderless drop-downs with our own arrow (Fusion's bevel clashes with the rounded field border).

    Skipped when the arrow file is missing, which keeps Qt's default look instead of an arrow-less box.
    """
    arrow = app_paths.resources_dir() / "theme" / f"arrow-down-{th.name}.svg"
    if not arrow.is_file():
        return ""
    return (
        "QComboBox::drop-down, QDateEdit::drop-down { border: none; background: transparent; width: 26px; }\n"
        f'QComboBox::down-arrow, QDateEdit::down-arrow {{ image: url("{arrow.as_posix()}"); width: 14px; height: 14px; }}'
    )


def stylesheet(th: Theme) -> str:
    return f"""
* {{ font-size: 14px; }}
QWidget {{ color: {th.text}; }}
QMainWindow, QDialog, QWidget#page {{ background: {th.bg}; }}
QLabel {{ background: transparent; }}
QLabel#heading {{ font-size: 22px; font-weight: 600; }}
QLabel#subheading {{ font-size: 16px; font-weight: 600; }}
QLabel#muted {{ color: {th.muted}; }}
QLabel#kpi {{ font-size: 28px; font-weight: 600; }}
QLabel#ltr {{ color: {th.text}; }}
QLabel#error {{ color: {th.danger}; font-weight: 600; }}
QFrame#card {{ background: {th.surface}; border: 1px solid {th.border}; border-radius: 10px; }}
QFrame#banner {{ background: {th.banner_bg}; border: 1px solid {th.warning}; border-radius: 8px; }}
QFrame#banner QLabel {{ color: {th.banner_text}; }}
QPushButton {{
    background: {th.surface}; color: {th.text}; border: 1px solid {th.border};
    border-radius: 8px; padding: 8px 16px; min-height: 22px;
}}
QPushButton:hover {{ background: {th.surface_alt}; }}
QPushButton:focus {{ border: 2px solid {th.accent}; padding: 7px 15px; }}
QPushButton:disabled {{ color: {th.muted}; background: {th.bg}; }}
QPushButton#primary {{ background: {th.accent}; color: {th.accent_text}; border: 1px solid {th.accent}; font-weight: 600; }}
QPushButton#primary:hover {{ background: {th.accent_hover}; }}
QPushButton#primary:disabled {{ background: {th.surface_alt}; color: {th.muted}; border-color: {th.border}; }}
QPushButton#danger {{ color: {th.danger}; }}
QToolButton {{ background: transparent; border: 1px solid transparent; border-radius: 8px; padding: 6px; }}
QToolButton:hover {{ background: {th.surface_alt}; }}
QToolButton:focus {{ border: 2px solid {th.accent}; }}
QToolButton:checked {{ background: {th.accent_soft}; border: 1px solid {th.accent}; }}
QLineEdit, QPlainTextEdit, QTextEdit, QComboBox, QSpinBox, QDateEdit {{
    background: {th.surface}; border: 1px solid {th.border}; border-radius: 6px; padding: 6px 8px;
    selection-background-color: {th.selection}; selection-color: {th.selection_text};
}}
QLineEdit:focus, QPlainTextEdit:focus, QComboBox:focus, QSpinBox:focus {{ border: 2px solid {th.accent}; padding: 5px 7px; }}
{_arrow_rules(th)}
QComboBox QAbstractItemView {{ background: {th.surface}; selection-background-color: {th.selection}; selection-color: {th.selection_text}; }}
QCheckBox {{ spacing: 8px; }}
QTableWidget, QTableView, QListWidget, QTreeView {{
    background: {th.surface}; border: 1px solid {th.border}; border-radius: 8px; gridline-color: {th.border};
    alternate-background-color: {th.surface_alt}; selection-background-color: {th.selection}; selection-color: {th.selection_text};
}}
QTableWidget::item, QTableView::item {{ padding: 4px 8px; }}
QTableWidget::item:selected, QTableView::item:selected, QListWidget::item:selected {{ background: {th.selection}; color: {th.selection_text}; }}
QHeaderView::section {{
    background: {th.surface_alt}; color: {th.text}; border: none; border-bottom: 1px solid {th.border};
    padding: 8px; font-weight: 600;
}}
QListWidget#sidebar {{ background: {th.surface}; border: none; border-left: 1px solid {th.border}; border-radius: 0; padding: 8px 4px; outline: 0; }}
QListWidget#sidebar::item {{ padding: 10px 12px; border-radius: 8px; margin: 2px 4px; }}
QListWidget#sidebar::item:selected {{ background: {th.accent_soft}; color: {th.accent}; font-weight: 600; }}
QListWidget#sidebar::item:hover {{ background: {th.surface_alt}; }}
QToolBar {{ background: {th.surface}; border: none; border-bottom: 1px solid {th.border}; spacing: 8px; padding: 6px 8px; }}
QStatusBar {{ background: {th.surface}; border-top: 1px solid {th.border}; }}
QMenu {{ background: {th.surface}; border: 1px solid {th.border}; padding: 4px; }}
QMenu::item {{ padding: 6px 24px; border-radius: 4px; }}
QMenu::item:selected {{ background: {th.selection}; color: {th.selection_text}; }}
QToolTip {{ background: {th.surface}; color: {th.text}; border: 1px solid {th.border}; padding: 4px 8px; }}
QProgressBar {{ background: {th.surface_alt}; border: 1px solid {th.border}; border-radius: 6px; text-align: center; min-height: 16px; }}
QProgressBar::chunk {{ background: {th.accent}; border-radius: 5px; }}
QGroupBox {{ border: 1px solid {th.border}; border-radius: 8px; margin-top: 12px; padding: 12px; }}
QGroupBox::title {{ subcontrol-origin: margin; subcontrol-position: top right; padding: 0 8px; }}
QScrollBar:vertical {{ background: transparent; width: 12px; margin: 0; }}
QScrollBar::handle:vertical {{ background: {th.border}; border-radius: 6px; min-height: 24px; }}
QScrollBar:horizontal {{ background: transparent; height: 12px; margin: 0; }}
QScrollBar::handle:horizontal {{ background: {th.border}; border-radius: 6px; min-width: 24px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
"""


def _palette(th: Theme) -> QPalette:
    p = QPalette()
    p.setColor(QPalette.ColorRole.Window, QColor(th.bg))
    p.setColor(QPalette.ColorRole.WindowText, QColor(th.text))
    p.setColor(QPalette.ColorRole.Base, QColor(th.surface))
    p.setColor(QPalette.ColorRole.AlternateBase, QColor(th.surface_alt))
    p.setColor(QPalette.ColorRole.Text, QColor(th.text))
    p.setColor(QPalette.ColorRole.Button, QColor(th.surface))
    p.setColor(QPalette.ColorRole.ButtonText, QColor(th.text))
    p.setColor(QPalette.ColorRole.Highlight, QColor(th.selection))
    p.setColor(QPalette.ColorRole.HighlightedText, QColor(th.selection_text))
    p.setColor(QPalette.ColorRole.PlaceholderText, QColor(th.muted))
    p.setColor(QPalette.ColorRole.ToolTipBase, QColor(th.surface))
    p.setColor(QPalette.ColorRole.ToolTipText, QColor(th.text))
    return p


def apply_theme(app: QApplication, name: str) -> Theme:
    global _current
    th = THEMES.get(name, LIGHT)
    _current = th
    app.setStyle("Fusion")
    app.setPalette(_palette(th))
    app.setStyleSheet(stylesheet(th))
    return th
