"""Qt setup: Fusion style, right-to-left layout, Hebrew Qt strings, the light theme (colours + one stylesheet)
and the SVG icon loader. Every other UI module takes its colours from COLORS / DEADLINE_COLORS and its icons
from icon(), so the look is changed in this file only."""

from __future__ import annotations

import functools
import gc
import sys
from pathlib import Path
from string import Template

from PySide6.QtCore import QByteArray, QLibraryInfo, QLocale, Qt, QTimer, QTranslator
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPalette, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QApplication

from manager_ist import APP_NAME, logic

HEBREW = QLocale(QLocale.Language.Hebrew, QLocale.Country.Israel)

# Design tokens of the light theme. Spacing is 4/8/12/16 px, the corner radius is 6 px.
COLORS = {
    "bg": "#F5F6FA",  # window background
    "surface": "#FFFFFF",  # cards, inputs, tables
    "surface_alt": "#EEF0F6",  # table headers, hover
    "border": "#D5D9E4",
    "text": "#1B1F2A",
    "muted": "#566074",  # secondary text, default icon colour
    "disabled": "#7A8398",
    "accent": "#4338CA",  # indigo
    "accent_hover": "#3730A3",
    "accent_soft": "#E6E8FB",
    "accent_text": "#FFFFFF",
    "selection": "#DDE0FA",
    "danger": "#B42318",
    "danger_soft": "#FDE8E6",
    "danger_border": "#E8B4AE",
    "blue": "#2563EB",  # the total-tasks card
    "yellow": "#EAB308",  # the in-progress card
}

# Deadline state (logic.DEADLINE_*) -> (dot colour, text colour, soft background). A colour is always shown
# together with its text label, never alone.
_GREY = ("#98A2B3", "#475467", "#F0F2F6")
DEADLINE_COLORS = {
    logic.DEADLINE_OK: ("#22A06B", "#146C43", "#E3F4EC"),
    logic.DEADLINE_SOON: ("#F97316", "#9A3412", "#FFEDD5"),  # orange
    logic.DEADLINE_OVERDUE: ("#D92D20", "#B42318", "#FDE8E6"),
    logic.DEADLINE_NONE: _GREY,
    logic.DEADLINE_CLOSED: _GREY,
}


def resource_path(name: str) -> Path:
    """A file in manager_ist/resources, both when run from source and inside a PyInstaller bundle."""
    if hasattr(sys, "_MEIPASS"):
        base = Path(sys._MEIPASS)
    else:
        base = Path(__file__).resolve().parents[2]
    return base / "manager_ist" / "resources" / name


# ------------------------------------------------------------------------------------------------ Qt strings


# Standard Qt texts that qtbase_he.qm leaves in English (found by probing the catalog).
_GAPS = {
    ("QPlatformTheme", "Yes"): "כן",
    ("QPlatformTheme", "&Yes"): "&כן",
    ("QPlatformTheme", "No"): "לא",
    ("QPlatformTheme", "&No"): "&לא",
    ("QPlatformTheme", "Show Details..."): "הצג פרטים…",
    ("QPlatformTheme", "Hide Details..."): "הסתר פרטים…",
    ("QDialogButtonBox", "Cancel"): "ביטול",
    ("QDialogButtonBox", "Show Details..."): "הצג פרטים…",
    ("QDialogButtonBox", "Hide Details..."): "הסתר פרטים…",
    ("QMessageBox", "Show Details..."): "הצג פרטים…",
    ("QMessageBox", "Hide Details..."): "הסתר פרטים…",
}


class _GapTranslator(QTranslator):
    def translate(self, context, source_text, disambiguation=None, n=-1):
        # None means "not found" and Qt asks the next translator. "" would blank the string.
        return _GAPS.get((context, source_text))

    def isEmpty(self):
        return False


def _install_translators(app: QApplication) -> None:
    qt_he = QTranslator(app)
    # The copy bundled with the app first (it never depends on where a frozen build puts Qt's own files).
    for folder in (str(resource_path("qt_translations")), QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)):
        if qt_he.load(HEBREW, "qtbase", "_", folder):
            app.installTranslator(qt_he)
            break
    gaps = _GapTranslator(app)
    app.installTranslator(gaps)
    app._rm_translators = (qt_he, gaps)  # the Python wrappers must outlive the call


def _collect_garbage_on_gui_thread(app: QApplication) -> None:
    """Python's automatic garbage collector can run inside a worker thread and would then destroy Qt objects
    there, which crashes Qt. So collect only from a GUI-thread timer."""
    if gc.isenabled():
        gc.disable()
        timer = QTimer(app)
        timer.setInterval(2000)
        timer.timeout.connect(gc.collect)
        timer.start()


def configure_application(app: QApplication) -> None:
    """Fusion style, RTL layout, Hebrew locale and Qt strings, Segoe UI 10 pt and the light theme."""
    app.setApplicationName(APP_NAME)
    app.setStyle("Fusion")
    app.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
    QLocale.setDefault(HEBREW)
    _install_translators(app)
    app.setFont(QFont("Segoe UI", 10))
    app.setWindowIcon(QIcon(str(resource_path("app.ico"))))
    app.setPalette(_palette())
    app.setStyleSheet(stylesheet())
    _collect_garbage_on_gui_thread(app)


# ------------------------------------------------------------------------------------------------ theme


def _palette() -> QPalette:
    """Palette for what the stylesheet does not cover (calendar popup, native-looking parts, text selection)."""
    c = {name: QColor(value) for name, value in COLORS.items()}
    palette = QPalette()
    for role, color in (
        (QPalette.ColorRole.Window, "bg"),
        (QPalette.ColorRole.WindowText, "text"),
        (QPalette.ColorRole.Base, "surface"),
        (QPalette.ColorRole.AlternateBase, "surface_alt"),
        (QPalette.ColorRole.Text, "text"),
        (QPalette.ColorRole.Button, "surface"),
        (QPalette.ColorRole.ButtonText, "text"),
        (QPalette.ColorRole.Highlight, "selection"),
        (QPalette.ColorRole.HighlightedText, "text"),
        (QPalette.ColorRole.PlaceholderText, "disabled"),
        (QPalette.ColorRole.ToolTipBase, "surface"),
        (QPalette.ColorRole.ToolTipText, "text"),
    ):
        palette.setColor(role, c[color])
    palette.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Text, c["disabled"])
    palette.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.ButtonText, c["disabled"])
    palette.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.WindowText, c["disabled"])
    return palette


# Object names understood by the stylesheet: QFrame#card, QLabel#heading / #subheading / #muted / #error /
# #title / #chip, QPushButton#primary / #danger / #flat / #tile. QToolButton is flat by default.
_QSS = Template("""
QMainWindow, QDialog, QMessageBox { background: $bg; }
QLabel { background: transparent; }
QLabel#heading { font-size: 16pt; font-weight: 600; }
QLabel#subheading { font-size: 12pt; font-weight: 600; }
QLabel#muted { color: $muted; }
QLabel#error { color: $danger; }
QLabel#title { font-size: 28pt; font-weight: 700; color: $accent; }
QLabel#chip { background: $surface_alt; color: $muted; border-radius: 4px; padding: 2px 8px; }
QFrame#card { background: $surface; border: 1px solid $border; border-radius: 6px; }
QToolTip { background: $surface; color: $text; border: 1px solid $border; padding: 4px 8px; }

QPushButton {
    background: $surface; color: $text; border: 1px solid $border; border-radius: 6px;
    padding: 4px 16px; min-height: 20px;
}
QPushButton:hover { background: $surface_alt; }
QPushButton:pressed { background: $border; }
QPushButton:focus { border: 1px solid $accent; }
QPushButton:disabled { background: $bg; color: $disabled; border-color: $border; }
QPushButton#primary { background: $accent; color: $accent_text; border-color: $accent; font-weight: 600; }
QPushButton#primary:hover { background: $accent_hover; border-color: $accent_hover; }
QPushButton#primary:focus { border: 2px solid $text; }
QPushButton#primary:disabled { background: $surface_alt; color: $disabled; border-color: $border; }
QPushButton#danger { color: $danger; border-color: $danger_border; }
QPushButton#danger:hover { background: $danger_soft; }
QPushButton#danger:disabled { color: $disabled; border-color: $border; background: $bg; }
QPushButton#flat { background: transparent; border-color: transparent; }
QPushButton#flat:hover { background: $surface_alt; }
QToolButton {
    background: transparent; border: 1px solid transparent; border-radius: 6px;
    padding: 2px; min-width: 24px; min-height: 24px;
}
QToolButton:hover { background: $surface_alt; }
QToolButton:pressed, QToolButton:checked { background: $accent_soft; }
QToolButton:focus { border: 1px solid $accent; }

QLineEdit, QPlainTextEdit, QTextEdit, QSpinBox, QDoubleSpinBox, QComboBox, QDateEdit {
    background: $surface; color: $text; border: 1px solid $border; border-radius: 6px;
    padding: 3px 8px; min-height: 20px;
    selection-background-color: $selection; selection-color: $text;
}
QLineEdit:focus, QPlainTextEdit:focus, QTextEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus,
QComboBox:focus, QDateEdit:focus { border: 1px solid $accent; }
QLineEdit:disabled, QPlainTextEdit:disabled, QTextEdit:disabled, QSpinBox:disabled,
QDoubleSpinBox:disabled, QComboBox:disabled, QDateEdit:disabled { background: $bg; color: $disabled; }
QComboBox::drop-down, QDateEdit::drop-down { border: none; background: transparent; width: 26px; }
QComboBox::down-arrow, QDateEdit::down-arrow { image: url("$arrow"); width: 14px; height: 14px; }
QComboBox QAbstractItemView {
    background: $surface; border: 1px solid $border; outline: 0;
    selection-background-color: $selection; selection-color: $text;
}
QSpinBox, QDoubleSpinBox { qproperty-alignment: 'AlignRight | AlignVCenter'; }
QSpinBox::up-button, QDoubleSpinBox::up-button {
    width: 20px; border: none; subcontrol-origin: border; subcontrol-position: top right;
}
QSpinBox::down-button, QDoubleSpinBox::down-button {
    width: 20px; border: none; subcontrol-origin: border; subcontrol-position: bottom right;
}
QSpinBox::up-arrow, QDoubleSpinBox::up-arrow { image: url("$chevron_up"); width: 10px; height: 10px; }
QSpinBox::down-arrow, QDoubleSpinBox::down-arrow { image: url("$chevron_down"); width: 10px; height: 10px; }
QCheckBox, QRadioButton { spacing: 8px; }
QCheckBox:focus, QRadioButton:focus { background: $accent_soft; border-radius: 4px; }
QCheckBox:disabled, QRadioButton:disabled { color: $disabled; }

QTableView, QTableWidget, QListView, QListWidget, QTreeView {
    background: $surface; alternate-background-color: #F8F9FC; border: 1px solid $border; border-radius: 6px;
    gridline-color: #E7EAF2; outline: 0;
    selection-background-color: $selection; selection-color: $text;
}
QTableView::item, QTableWidget::item { padding: 2px 8px; }
QListView::item, QListWidget::item { border-radius: 4px; }
QListView::item:hover, QListWidget::item:hover { background: $surface_alt; }
QListView::item:selected, QListWidget::item:selected { background: $selection; color: $text; }
QHeaderView::section {
    background: $surface_alt; color: $text; border: none; border-bottom: 1px solid $border;
    padding: 6px 8px; font-weight: 600;
}
QTableCornerButton::section { background: $surface_alt; border: none; }

QCalendarWidget QWidget#qt_calendar_navigationbar { background: $surface_alt; }
QCalendarWidget QToolButton { color: $text; background: transparent; border-radius: 4px; padding: 2px 6px; }
QCalendarWidget QToolButton:hover { background: $border; }
QCalendarWidget QToolButton#qt_calendar_prevmonth { qproperty-icon: url("$chevron_right"); }
QCalendarWidget QToolButton#qt_calendar_nextmonth { qproperty-icon: url("$chevron_left"); }
QCalendarWidget QAbstractItemView:enabled {
    color: $text; selection-background-color: $accent; selection-color: $accent_text;
}

QTabWidget::pane { border: 1px solid $border; border-radius: 6px; background: $surface; top: -1px; }
QTabBar::tab {
    background: transparent; color: $muted; padding: 6px 16px; border: none;
    border-bottom: 2px solid transparent;
}
QTabBar::tab:hover { color: $text; }
QTabBar::tab:selected { color: $accent; border-bottom: 2px solid $accent; font-weight: 600; }

QGroupBox { border: 1px solid $border; border-radius: 6px; margin-top: 12px; padding: 12px 8px 8px 8px; }
QGroupBox::title { subcontrol-origin: margin; subcontrol-position: top right; padding: 0 8px; font-weight: 600; }

QMenu { background: $surface; border: 1px solid $border; padding: 4px; }
QMenu::item { padding: 6px 24px; border-radius: 4px; }
QMenu::item:selected { background: $selection; color: $text; }
QMenu::item:disabled { color: $disabled; }
QMenu::separator { height: 1px; background: $border; margin: 4px 8px; }

QScrollBar:vertical { background: transparent; width: 12px; margin: 0; }
QScrollBar:horizontal { background: transparent; height: 12px; margin: 0; }
QScrollBar::handle:vertical { background: $border; border-radius: 4px; min-height: 28px; margin: 2px; }
QScrollBar::handle:horizontal { background: $border; border-radius: 4px; min-width: 28px; margin: 2px; }
QScrollBar::handle:hover { background: $disabled; }
QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; }
QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }

QProgressBar {
    background: $surface_alt; border: none; border-radius: 4px; min-height: 8px; max-height: 8px;
    qproperty-textVisible: false;
}
QProgressBar::chunk { background: $accent; border-radius: 4px; }

QPushButton#tile {
    text-align: left; padding: 12px 16px; min-height: 28px; font-size: 11pt;
}
""")


def stylesheet() -> str:
    """The one stylesheet of the application (light theme)."""
    paths = {
        "arrow": "theme/arrow-down-light.svg",  # drop-down arrow: Fusion's own bevel clashes with rounded borders
        "chevron_up": "icons/chevron-up.svg",
        "chevron_down": "icons/chevron-down.svg",
        "chevron_left": "icons/chevron-left.svg",
        "chevron_right": "icons/chevron-right.svg",
    }
    return _QSS.substitute(COLORS, **{key: resource_path(value).as_posix() for key, value in paths.items()})


# ------------------------------------------------------------------------------------------------ icons


@functools.cache
def icon(name: str, color: str | None = None) -> QIcon:
    """The Tabler icon resources/icons/<name>.svg drawn in `color` (default: the muted text colour).

    Icons are never flipped automatically: pick the left/right variant that suits the right-to-left layout.
    """
    svg = resource_path(f"icons/{name}.svg").read_text(encoding="utf-8")
    svg = svg.replace("currentColor", color or COLORS["muted"])
    pixmap = QPixmap(48, 48)  # drawn at twice the logical size so it stays sharp at 125-150 % scaling
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    QSvgRenderer(QByteArray(svg.encode("utf-8"))).render(painter)
    painter.end()
    pixmap.setDevicePixelRatio(2)
    return QIcon(pixmap)
