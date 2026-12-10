"""Developer tool (not part of the program): builds researchmanager/resources/app.ico from the supplied figure.

    uv run python tools/make_app_icon.py [output.ico]

128 px and larger show the whole figure. The small sizes (16-64 px: title bars, the taskbar, the sidebar)
show a close-up of the head, vest and clipboard, and the black outlines are thickened in proportion to the
shrinking so that they stay about one pixel wide instead of fading into grey dots. Needs only PySide6.
"""

from __future__ import annotations

import os
import struct
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QRect, QRectF, Qt  # noqa: E402
from PySide6.QtGui import QColor, QGuiApplication, QImage, QPainter  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "packaging" / "app_icon_source.png"
TARGET = ROOT / "researchmanager" / "resources" / "app.ico"
BACKGROUND = "#4338CA"  # the accent colour of the program
SIZES = (16, 24, 32, 48, 64, 128, 256)
CLOSE_UP_UP_TO = 64  # sizes up to this one use the close-up
CLOSE_UP = QRect(318, 0, 612, 612)  # head, helmet, vest and clipboard of the 1254 px figure
LINE_PX = {16: 0.4, 24: 0.55, 32: 0.7, 48: 0.9, 64: 1.1}  # wanted outline width in the icon, in pixels, per size
OUTLINE_IN_SOURCE = 11  # the figure's own outline is about this many pixels wide


def thicken(figure: QImage, radius: int) -> QImage:
    """The figure with every dark outline `radius` pixels thicker (darkest colour wins in the overlaps)."""
    if radius <= 0:
        return figure
    out = QImage(figure.size(), QImage.Format.Format_ARGB32_Premultiplied)
    out.fill(Qt.GlobalColor.transparent)
    painter = QPainter(out)
    painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Darken)
    for dy in range(-radius, radius + 1):
        for dx in range(-radius, radius + 1):
            if dx * dx + dy * dy <= radius * radius:
                painter.drawImage(dx, dy, figure)
    painter.end()
    return out


def render(source: QImage, size: int) -> QImage:
    """One icon image: the figure on a rounded square in the accent colour."""
    if size <= CLOSE_UP_UP_TO:
        figure = source.copy(CLOSE_UP)
        grow = round((LINE_PX[size] * figure.width() / size - OUTLINE_IN_SOURCE) / 2)
        figure = thicken(figure, grow)
    else:
        figure = source
    icon = QImage(size, size, QImage.Format.Format_ARGB32)
    icon.fill(Qt.GlobalColor.transparent)
    painter = QPainter(icon)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(BACKGROUND))
    radius = size * 0.22
    painter.drawRoundedRect(QRectF(0, 0, size, size), radius, radius)
    margin = size * 0.06 if size <= CLOSE_UP_UP_TO else size * 0.05
    room = size - 2 * margin
    scale = min(room / figure.width(), room / figure.height())
    width, height = max(1, round(figure.width() * scale)), max(1, round(figure.height() * scale))
    shown = figure.scaled(
        width, height, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation
    )
    painter.drawImage(round((size - width) / 2), round((size - height) / 2), shown)
    painter.end()
    return icon


def png_bytes(image: QImage) -> bytes:
    data = QByteArray()
    buffer = QBuffer(data)
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    image.save(buffer, "PNG")
    return bytes(data)


def write_ico(path: Path, images: dict[int, QImage]) -> None:
    """An .ico file whose images are PNGs (Windows Vista and later read them)."""
    pngs = [(size, png_bytes(image)) for size, image in sorted(images.items())]
    offset = 6 + 16 * len(pngs)
    header = struct.pack("<HHH", 0, 1, len(pngs))
    entries, body = b"", b""
    for size, data in pngs:
        entries += struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(data), offset + len(body))
        body += data
    path.write_bytes(header + entries + body)


def main() -> None:
    _app = QGuiApplication.instance() or QGuiApplication([])
    source = QImage(str(SOURCE)).convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
    if source.isNull():
        sys.exit(f"cannot read {SOURCE}")
    images = {size: render(source, size) for size in SIZES}
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else TARGET
    write_ico(target, images)
    print(f"{target}: {', '.join(str(s) for s in SIZES)} px, {target.stat().st_size} bytes")


if __name__ == "__main__":
    main()
