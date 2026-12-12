"""Audit the built exe through the manifest the spec wrote, then write dist/SHA256SUMS.txt.

Usage:  python packaging/build_check.py            (after PyInstaller; run by build.bat)
Exit code 0 only if every required part is in the exe and every forbidden part is absent.
"""

from __future__ import annotations

import fnmatch
import hashlib
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EXE = ROOT / "dist" / "Manager-ist.exe"
MANIFEST = ROOT / "build" / "bundle_manifest.txt"

# (label, glob matched case-insensitively against the path inside the exe, forward slashes)
REQUIRED = [
    ("Qt Windows platform plugin", "*/platforms/qwindows.dll"),
    ("Qt SVG library (icons)", "*/Qt6Svg.dll"),
    ("Qt SVG image plugin", "*/imageformats/qsvg.dll"),
    ("Qt ICO image plugin (app.ico)", "*/imageformats/qico.dll"),
    ("SQLite module", "_sqlite3.pyd"),
    ("SQLite library", "sqlite3.dll"),
    ("Excel library", "openpyxl.cell.cell"),  # compiled Python modules are listed by their dotted name
    ("Qt Hebrew translation", "manager_ist/resources/qt_translations/qtbase_he.qm"),
    ("application icon", "manager_ist/resources/app.ico"),
    ("icon set", "manager_ist/resources/icons/plus.svg"),
]
FORBIDDEN = [
    ("Qt network stack", "*Qt6Network*"),
    ("Qt network plugins", "*/plugins/networkinformation/*"),
    ("Qt TLS plugins", "*/plugins/tls/*"),
    ("TLS (Python ssl)", "_ssl.pyd"),
    ("TLS library", "libssl-*.dll"),
    # never loaded, yet unpacked and virus-scanned at every start of the one-file exe (the spec drops them)
    ("software OpenGL", "*/opengl32sw.dll"),
    ("Qt's own translations (the program has its own)", "pyside6/translations/*"),
    ("Qt Direct2D platform", "*/platforms/qdirect2d.dll"),
    *(
        ("unused image format", f"*/imageformats/{name}.dll")  # only qico (app.ico) and qsvg (icons) are read
        for name in ("qgif", "qicns", "qjpeg", "qtga", "qtiff", "qwbmp", "qwebp")
    ),
    ("bundled Universal CRT (Windows 10 has its own)", "api-ms-win-*"),
    ("bundled Universal CRT (Windows 10 has its own)", "ucrtbase.dll"),
    ("Qt Charts / Graphs (GPL)", "*Qt6Charts*"),
    ("Qt Graphs (GPL)", "*Qt6Graphs*"),
    ("QML / Quick", "*Qt6Qml*"),
    ("QML / Quick", "*Qt6Quick*"),
    ("Qt WebEngine", "*Qt6WebEngine*"),
    ("Qt SQL", "*Qt6Sql*"),
    ("Tk / Tcl", "_tkinter.pyd"),
    ("pytest", "_pytest*"),
    ("Python ssl module", "ssl"),
    ("tkinter", "tkinter*"),
    ("workspace data", "*/*.db"),  # a data file has a folder; the module manager_ist.db has none
    ("workspace data", "*/*.sqlite*"),
]


def main() -> int:
    if not EXE.is_file() or not MANIFEST.is_file():
        print(f"ERROR: {EXE} or {MANIFEST} is missing - build first")
        return 2
    names = MANIFEST.read_text(encoding="utf-8").splitlines()
    low = [n.lower() for n in names]

    def hits(pattern: str) -> list[str]:
        return [n for n in low if fnmatch.fnmatchcase(n, pattern.lower())]

    problems = []
    print(f"Bundle audit of {EXE.name} ({EXE.stat().st_size / 1e6:.1f} MB, {len(names)} parts)")
    for label, pattern in REQUIRED:
        found = bool(hits(pattern))
        print(f"  {'ok     ' if found else 'MISSING'} {label}")
        if not found:
            problems.append(f"missing: {label}")
    for label, pattern in FORBIDDEN:
        found = hits(pattern)
        if found:
            print(f"  FORBIDDEN {label}: {found[0]}")
            problems.append(f"forbidden: {label}")
    icons = [n for n in low if n.startswith("manager_ist/resources/icons/")]
    print(f"  {len(icons)} icons bundled")

    exe_bytes = EXE.read_bytes()
    if b'requestedExecutionLevel level="asInvoker"' in exe_bytes:  # the manifest inside the exe
        print("  ok      runs without administrator rights (asInvoker)")
    else:
        print("  NOT asInvoker: the exe would ask Windows for administrator rights")
        problems.append("the exe does not run as the invoking user")

    digest = hashlib.sha256(exe_bytes).hexdigest()
    (EXE.parent / "SHA256SUMS.txt").write_text(f"{digest} *{EXE.name}\n", encoding="ascii")
    print(f"  SHA-256 {digest}")
    if problems:
        print("AUDIT FAILED: " + "; ".join(problems))
        return 1
    print("AUDIT OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
