"""Local SVG icons (Tabler, MIT) recoloured at load time. No fonts, no network, no shell icons."""

from __future__ import annotations

from functools import lru_cache, cache

from PySide6.QtCore import QByteArray, QRectF, Qt
from PySide6.QtGui import QIcon, QImage, QPainter, QPixmap, QTransform
from PySide6.QtSvg import QSvgRenderer

from researchmanager import app_paths
from researchmanager.ui import theme

# Icons whose meaning is directional are mirrored under right-to-left layouts.
DIRECTIONAL = {"chevron-left", "chevron-right", "arrow-left", "arrow-right", "arrow-back-up", "layout-sidebar-right-collapse", "layout-sidebar-right-expand"}


@cache
def _svg_text(name: str) -> str:
    return (app_paths.icons_dir() / f"{name}.svg").read_text(encoding="utf-8")


def _render(name: str, color: str, size: int, mirror: bool) -> QPixmap:
    scale = 2  # crisp at 125-200 % scaling
    svg = _svg_text(name).replace("currentColor", color)
    renderer = QSvgRenderer(QByteArray(svg.encode("utf-8")))
    image = QImage(size * scale, size * scale, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    renderer.render(painter, QRectF(0, 0, size * scale, size * scale))
    painter.end()
    if mirror:
        image = image.transformed(QTransform().scale(-1, 1))
    pixmap = QPixmap.fromImage(image)
    pixmap.setDevicePixelRatio(scale)
    return pixmap


@lru_cache(maxsize=512)
def _cached_icon(name: str, normal: str, active: str, size: int, mirror: bool) -> QIcon:
    icon = QIcon()
    icon.addPixmap(_render(name, normal, size, mirror), QIcon.Mode.Normal)
    icon.addPixmap(_render(name, active, size, mirror), QIcon.Mode.Selected)
    icon.addPixmap(_render(name, active, size, mirror), QIcon.Mode.Active)
    icon.addPixmap(_render(name, theme.current().muted, size, mirror), QIcon.Mode.Disabled)
    return icon


def icon(name: str, *, size: int = 22, color: str | None = None, active: str | None = None, rtl: bool = True) -> QIcon:
    th = theme.current()
    mirror = rtl and name in DIRECTIONAL
    return _cached_icon(name, color or th.muted, active or color or th.accent, size, mirror)


def clear_cache() -> None:
    """Call after a theme switch so icons pick up the new colours."""
    _cached_icon.cache_clear()
