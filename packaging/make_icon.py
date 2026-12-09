"""Generate researchmanager/resources/app.ico (multi-size, PNG-compressed) from packaging/assets/app_icon_source.png
(the project owner's supplied line-art figure on a transparent background).

Dev-time tool: the generated .ico is committed. Usage:  uv run python packaging/make_icon.py
"""

from __future__ import annotations

import os
import struct
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QBuffer, QIODevice, QRectF, Qt  # noqa: E402
from PySide6.QtGui import QColor, QGuiApplication, QImage, QPainter, QPainterPath  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
SIZES = (16, 24, 32, 48, 64, 128, 256)
BACKGROUND = QColor("#4338ca")  # the application's indigo accent
SOURCE = ROOT / "packaging" / "assets" / "app_icon_source.png"
# Opaque bounding box of the figure inside the 1254x1254 source: x 382..870, y 12..1240.
FULL_FIGURE = QRectF(382, 12, 488, 1228)
# Helmet, face and clipboard only: stays readable at 16-32 px.
UPPER_BODY = QRectF(266, 12, 720, 720)
TARGET = ROOT / "researchmanager" / "resources" / "app.ico"


def render(size: int, source: QImage) -> bytes:
    image = QImage(size, size, QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    path = QPainterPath()
    path.addRoundedRect(QRectF(0, 0, size, size), size * 0.22, size * 0.22)
    painter.fillPath(path, BACKGROUND)
    crop = UPPER_BODY if size < 96 else FULL_FIGURE
    margin = size * (0.08 if size < 96 else 0.07)
    box = size - 2 * margin
    scale = min(box / crop.width(), box / crop.height())
    target = QRectF(0, 0, crop.width() * scale, crop.height() * scale)
    target.moveCenter(QRectF(0, 0, size, size).center())
    painter.setClipPath(path)
    painter.drawImage(target, source, crop)
    painter.end()
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    image.save(buffer, "PNG")
    return bytes(buffer.data())


def main() -> int:
    _app = QGuiApplication(sys.argv[:1])
    source = QImage(str(SOURCE))
    assert not source.isNull(), SOURCE
    pngs = [(size, render(size, source)) for size in SIZES]
    header = struct.pack("<HHH", 0, 1, len(pngs))
    offset = 6 + 16 * len(pngs)
    entries, payload = b"", b""
    for size, data in pngs:
        dim = 0 if size >= 256 else size
        entries += struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(data), offset + len(payload))
        payload += data
    TARGET.write_bytes(header + entries + payload)
    print(f"wrote {TARGET} ({TARGET.stat().st_size} bytes, sizes {SIZES})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
