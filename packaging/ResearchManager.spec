# -*- mode: python ; coding: utf-8 -*-
# PyInstaller spec: one-folder, windowed, no console, no UPX, no network stack.
# Build with build.bat (or: uv run pyinstaller packaging/ResearchManager.spec --noconfirm).
from pathlib import Path

ROOT = Path(SPECPATH).resolve().parent
RES = ROOT / "researchmanager" / "resources"

# Qt modules and stdlib packages the product must never ship: no network/web/QML stack, no GUI toolkit
# alternatives, no TLS. (hashlib's libcrypto is kept: it is used for SHA-256 file hashing only.)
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
    datas=[(str(RES), "researchmanager/resources")],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=EXCLUDES,
    noarchive=False,
)

# PyInstaller's PySide6 hook ships every "generic" input plugin. The TUIO touch plugin links Qt6Network, which is
# the only reason Qt6Network.dll would be in the bundle: drop both (verified with pefile: nothing else imports it).
DROP_BINARIES = ("pyside6/plugins/generic/qtuiotouchplugin", "pyside6/qt6network")
a.binaries = [b for b in a.binaries if not b[0].replace("\\", "/").lower().startswith(DROP_BINARIES)]

pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="ResearchManager",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    icon=str(RES / "app.ico"),
    version=str(ROOT / "packaging" / "version_info.txt"),
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="ResearchManager",
)
