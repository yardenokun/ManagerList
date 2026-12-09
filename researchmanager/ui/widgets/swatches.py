"""Colour and icon pickers made of labelled buttons (no QColorDialog: its texts are not Hebrew).

Colours are paired with a Hebrew name (tooltip + accessible name) and a check mark on the selected swatch, so
colour is never the only carrier of meaning. Values are ``#rrggbb`` strings / bundled icon names, or ``None``.
"""

from __future__ import annotations

import re

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QButtonGroup, QGridLayout, QToolButton, QWidget

from researchmanager import app_paths
from researchmanager.i18n import t
from researchmanager.ui import icons

# (hex, catalog key) - mid-tone colours that stay legible as chips on both light and dark backgrounds.
PALETTE: tuple[tuple[str, str], ...] = (
    ("#4338ca", "color.indigo"),
    ("#175cd3", "color.blue"),
    ("#0e7490", "color.teal"),
    ("#18794e", "color.green"),
    ("#4d7c0f", "color.olive"),
    ("#b45309", "color.amber"),
    ("#c2410c", "color.orange"),
    ("#b42318", "color.red"),
    ("#be185d", "color.pink"),
    ("#7e22ce", "color.purple"),
    ("#555e72", "color.gray"),
    ("#78350f", "color.brown"),
)
HEX_RE = re.compile(r"^#[0-9a-fA-F]{6}$")

# Icon names (bundled Tabler subset) offered for work types; the catalog key is "icon.<name>".
WORK_ICONS: tuple[str, ...] = (
    "flask", "microscope", "briefcase", "tool", "shopping-cart", "school", "report", "checklist", "calendar", "clock",
    "database", "file", "folder", "users", "flag", "chart-bar", "settings", "route", "sitemap", "git-branch", "link",
    "tag", "bell", "home",
)

_PER_ROW = 6


def _on_color(hex_color: str) -> str:
    """Black or white, whichever contrasts with the chip (for the check mark)."""
    r, g, b = (int(hex_color[i : i + 2], 16) for i in (1, 3, 5))
    return "#000000" if (0.299 * r + 0.587 * g + 0.114 * b) > 150 else "#ffffff"


class _Chooser(QWidget):
    """Shared plumbing: exclusive checkable buttons keyed by value, plus a "none" button."""

    value_changed = Signal(object)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._grid = QGridLayout(self)
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setSpacing(6)
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self._buttons: dict[object, QToolButton] = {}
        self._count = 0
        self._value: object = None

    def _add(self, value: object, name: str, button: QToolButton) -> None:
        button.setCheckable(True)
        button.setToolTip(name)
        button.setAccessibleName(name)
        button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._group.addButton(button)
        self._buttons[value] = button
        self._grid.addWidget(button, self._count // _PER_ROW, self._count % _PER_ROW)
        self._count += 1
        button.clicked.connect(lambda _checked=False, v=value: self._choose(v))

    def _choose(self, value: object) -> None:
        if value != self._value:
            self._value = value
            self.value_changed.emit(value)

    def value(self) -> object:
        return self._value

    def set_value(self, value: object) -> None:
        raise NotImplementedError

    def setEnabled(self, enabled: bool) -> None:  # noqa: N802 - Qt override
        super().setEnabled(enabled)


class ColorSwatchPicker(_Chooser):
    """Pick one of the curated colours, "no colour", or keep an existing custom ``#rrggbb`` value."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._custom: str | None = None
        self._none = QToolButton()
        self._none.setIcon(icons.icon("ban", size=18))
        self._none.setFixedSize(QSize(30, 30))
        self._add(None, t("color.none"), self._none)
        for hex_color, key in PALETTE:
            button = QToolButton()
            button.setFixedSize(QSize(30, 30))
            button.setStyleSheet(self._chip_css(hex_color))
            self._add(hex_color, t(key), button)
        self._none.setChecked(True)

    @staticmethod
    def _chip_css(hex_color: str) -> str:
        return (
            f"QToolButton {{ background: {hex_color}; border: 2px solid transparent; border-radius: 15px; }}"
            f"QToolButton:checked {{ border: 3px solid #ffffff; outline: 2px solid {hex_color}; }}"
            f"QToolButton:focus {{ border: 2px solid #ffffff; }}"
        )

    def _mark_checked(self) -> None:
        for value, button in self._buttons.items():
            hex_color = value if isinstance(value, str) else None
            if hex_color is not None:
                button.setIcon(icons.icon("check", size=18, color=_on_color(hex_color)) if button.isChecked() else QIcon())

    def _choose(self, value: object) -> None:
        super()._choose(value)
        self._mark_checked()

    def set_value(self, value: object) -> None:
        text = str(value).lower() if value else None
        if text is not None and not HEX_RE.match(text):
            text = None
        if text is not None and text not in self._buttons:
            self._add_custom(text)
        button = self._buttons.get(text)
        if button is not None:
            button.setChecked(True)
        self._value = text
        self._mark_checked()

    def _add_custom(self, hex_color: str) -> None:
        if self._custom is not None:  # only one custom chip at a time
            old = self._buttons.pop(self._custom)
            self._group.removeButton(old)
            old.setParent(None)
            old.deleteLater()
        button = QToolButton()
        button.setFixedSize(QSize(30, 30))
        button.setStyleSheet(self._chip_css(hex_color))
        self._add(hex_color, t("color.custom", value=hex_color), button)
        self._custom = hex_color


class IconPicker(_Chooser):
    """Pick one bundled icon (or none). Only icons that exist in the bundle are offered."""

    def __init__(self, parent: QWidget | None = None, *, names: tuple[str, ...] = WORK_ICONS) -> None:
        super().__init__(parent)
        folder = app_paths.icons_dir()
        self._none = QToolButton()
        self._none.setIcon(icons.icon("ban", size=20))
        self._none.setIconSize(QSize(20, 20))
        self._none.setFixedSize(QSize(34, 34))
        self._add(None, t("icon.none"), self._none)
        self._names = [n for n in names if (folder / f"{n}.svg").is_file()]
        for name in self._names:
            button = QToolButton()
            button.setIconSize(QSize(20, 20))
            button.setFixedSize(QSize(34, 34))
            button.setIcon(icons.icon(name, size=20))
            self._add(name, t(f"icon.{name}"), button)
        self._none.setChecked(True)

    def set_value(self, value: object) -> None:
        name = value if isinstance(value, str) and value in self._buttons else None
        self._buttons[name].setChecked(True)
        self._value = name

    def refresh_icons(self) -> None:
        for name in self._names:
            self._buttons[name].setIcon(icons.icon(name, size=20))
