# -*- mode: python ; coding: utf-8 -*-
# PyInstaller spec: ONE self-contained Manager-ist.exe (windowed, no console, no UPX, no network stack), and the
# same program as a folder (dist\Manager-ist\, zipped by build_check.py), see the end of this file.
# Build with build.bat (or: uv run pyinstaller packaging/Manager-ist.spec --noconfirm --clean).
from pathlib import Path

ROOT = Path(SPECPATH).resolve().parent
RES = ROOT / "manager_ist" / "resources"

# Qt modules and stdlib packages the product must never ship: no network/web/QML stack, no GUI toolkit
# alternatives, no TLS. "No sockets of our own" (CLAUDE.md rule 4) holds by ABSENCE: no Python module below
# is imported by code that runs in this program (PyInstaller's import graph was read for each), and a library
# update that starts to import one fails build_check.py and the self-test instead of shipping it.
# packaging/build_check.py lists the same names as FORBIDDEN_MODULES.
EXCLUDES = [
    "tkinter", "_tkinter", "turtle",
    "ssl", "_ssl",
    # Sockets and the protocols on top of them. Only these pulled them in: defusedxml.defuse_stdlib() (nothing
    # calls it), importlib.metadata (nothing uses it), xml.sax.saxutils (urllib.request) and multiprocessing.
    "socket", "_socket", "select", "selectors", "socketserver", "http", "urllib.request", "urllib.response",
    "urllib.error", "nturl2path", "ftplib", "netrc", "getpass", "xmlrpc", "email", "quopri",
    "smtplib", "poplib", "imaplib", "telnetlib", "nntplib", "asyncio", "webbrowser",
    # No child processes: subprocess is reached only by os.popen and multiprocessing, which nothing calls, and
    # concurrent.futures.process is the only importer of multiprocessing (the probe uses a ThreadPoolExecutor).
    "subprocess", "multiprocessing", "_multiprocessing", "concurrent.futures.process",
    # defusedxml.defuse_stdlib() is the only importer of these (the program reads XML through
    # defusedxml.ElementTree alone); xml.dom and xml.sax were bundled only through them.
    "defusedxml.cElementTree", "defusedxml.minidom", "defusedxml.pulldom", "defusedxml.sax",
    "defusedxml.expatbuilder", "defusedxml.expatreader", "defusedxml.xmlrpc", "xml.dom", "xml.sax",
    # Nothing reads a bz2- or lzma-compressed zip member (Excel and Word files are deflated); the importers
    # (zipfile, shutil) catch ImportError. tarfile is reached only by shutil.make_archive/unpack_archive.
    "bz2", "_bz2", "lzma", "_lzma", "tarfile",
    "PySide6.QtNetwork", "PySide6.QtQml", "PySide6.QtQuick", "PySide6.QtQuickWidgets", "PySide6.QtQuickControls2",
    "PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets", "PySide6.QtWebChannel", "PySide6.QtWebSockets",
    "PySide6.QtPdf", "PySide6.QtPdfWidgets", "PySide6.QtSql", "PySide6.QtTest", "PySide6.QtOpenGL",
    "PySide6.QtOpenGLWidgets", "PySide6.QtDBus", "PySide6.QtConcurrent", "PySide6.QtXml",
    "PySide6.QtCharts", "PySide6.QtGraphs", "PySide6.QtDataVisualization", "PySide6.QtMultimedia",
    "PySide6.Qt3DCore", "PySide6.QtBluetooth", "PySide6.QtNfc", "PySide6.QtSensors", "PySide6.QtSerialPort",
    "pytest", "_pytest", "pytestqt", "unittest", "pydoc", "doctest", "test", "setuptools", "pip", "distutils",
    # Interpreter shells and tools (sqlite3.__main__ is the only importer of code; importlib.metadata is only
    # the delayed import of importlib's find_distributions, and the top-level importer of email).
    "code", "codeop", "pdb", "lib2to3", "sqlite3.__main__", "importlib.metadata",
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
# deletes EVERY bundled file at EVERY start, so each file costs time on each launch (this filter drops 145 of
# 245 files and 32 of 89 MiB, measured on 2026-12-12 after the excludes above). A later feature that needs
# one of them removes its line here and its entry in build_check.py.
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
OPTIONS = dict(
    name="Manager-ist",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    icon=str(RES / "app.ico"),
    version=str(ROOT / "packaging" / "version_info.txt"),
)
exe = EXE(pyz, a.scripts, a.binaries, a.datas, [], **OPTIONS)

# The same program as a folder: dist\Manager-ist\Manager-ist.exe beside its _internal folder. Nothing is unpacked at
# start (0.5 s against 2.1 s for the one-file exe on the build PC) and it is not a self-extracting program, which is
# what antivirus heuristics block: Avast on the build PC stopped every fresh copy of the one-file exe (a ten-line
# PyInstaller hello world too, so it is the format, not the program) and ran this folder. Same files, same audit.
exe_in_folder = EXE(pyz, a.scripts, [], exclude_binaries=True, **OPTIONS)
folder = COLLECT(exe_in_folder, a.binaries, a.datas, strip=False, upx=False, name="Manager-ist")
