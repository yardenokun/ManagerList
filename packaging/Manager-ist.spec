# -*- mode: python ; coding: utf-8 -*-
# PyInstaller spec: ONE self-contained Manager-ist.exe (windowed, no console, no UPX, no network stack).
# Build with build.bat (or: uv run pyinstaller packaging/Manager-ist.spec --noconfirm --clean).
from pathlib import Path

ROOT = Path(SPECPATH).resolve().parent
RES = ROOT / "manager_ist" / "resources"

# Qt modules and stdlib packages the product must never ship: no network/web/QML stack, no GUI toolkit
# alternatives, no TLS.
EXCLUDES = [
    "tkinter", "_tkinter", "turtle",
    "ssl", "_ssl",
    "PySide6.QtNetwork", "PySide6.QtQml", "PySide6.QtQuick", "PySide6.QtQuickWidgets", "PySide6.QtQuickControls2",
    "PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets", "PySide6.QtWebChannel", "PySide6.QtWebSockets",
    "PySide6.QtPdf", "PySide6.QtPdfWidgets", "PySide6.QtSql", "PySide6.QtTest", "PySide6.QtOpenGL",
    "PySide6.QtOpenGLWidgets", "PySide6.QtDBus", "PySide6.QtConcurrent", "PySide6.QtXml",
    "PySide6.QtCharts", "PySide6.QtGraphs", "PySide6.QtDataVisualization", "PySide6.QtMultimedia",
    "PySide6.Qt3DCore", "PySide6.QtBluetooth", "PySide6.QtNfc", "PySide6.QtSensors", "PySide6.QtSerialPort",
    "pytest", "_pytest", "pytestqt", "unittest", "pydoc", "doctest", "test", "setuptools", "pip", "distutils",
]

a = Analysis(
    [str(ROOT / "main.py")],
    pathex=[str(ROOT)],
    binaries=[],
    datas=[(str(RES), "manager_ist/resources")],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[str(ROOT / "packaging" / "oscheck_hook.py")],  # the Hebrew message on a too-old Windows
    excludes=EXCLUDES,
    noarchive=False,
)

# Parts of the PySide6 / Python hooks that this program never loads. A one-file exe unpacks, virus-scans and
# deletes EVERY bundled file at EVERY start, so each file costs time on each launch (this filter drops 143 of
# 248 files and 30 of 88 MiB). A later feature that needs one of them removes its line here and its entry in
# build_check.py.
UNUSED = (
    # the TUIO touch plugin is the only user of Qt6Network.dll (the program has no network stack)
    "pyside6/plugins/generic/qtuiotouchplugin", "pyside6/qt6network",
    "pyside6/opengl32sw",  # 20 MB software OpenGL: the widgets paint with Qt's raster engine
    "pyside6/plugins/platforms/qdirect2d",  # only used with -platform direct2d
    "pyside6/translations/",  # the program loads its own resources/qt_translations/qtbase_he.qm (ui/app.py)
    # Windows 10 and 11 always use their own Universal CRT, whatever an app brings along; PyInstaller took
    # these copies from the PATH of the build PC
    "api-ms-win-", "ucrtbase",
)
# Qt probes every image plugin at start, but the program reads only app.ico and the SVG icons (PNG is built
# in). A feature that shows another image type (JPEG, GIF, TIFF, WebP) must add its plugin here.
IMAGE_PLUGINS = ("qico.dll", "qsvg.dll")


def unused(item):
    """True for a (name, source, kind) entry of a.binaries / a.datas that the program never loads."""
    name = item[0].replace("\\", "/").lower()
    if name.startswith("pyside6/plugins/imageformats/"):
        return name.rsplit("/", 1)[1] not in IMAGE_PLUGINS
    return name.startswith(UNUSED)


a.binaries = [b for b in a.binaries if not unused(b)]
a.datas = [d for d in a.datas if not unused(d)]

# What went into the exe, for packaging/build_check.py (a single exe cannot be inspected as a folder).
manifest = Path(SPECPATH).resolve().parent / "build" / "bundle_manifest.txt"
manifest.parent.mkdir(parents=True, exist_ok=True)
names = [item[0] for item in (*a.binaries, *a.datas, *a.pure)]
manifest.write_text("\n".join(sorted(n.replace("\\", "/") for n in names)), encoding="utf-8")

pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="Manager-ist",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    icon=str(RES / "app.ico"),
    version=str(ROOT / "packaging" / "version_info.txt"),
)
