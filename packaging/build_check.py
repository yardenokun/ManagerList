"""Audit the built exe through the manifest the spec wrote, check the folder form of the program, zip it, and
write dist/SHA256SUMS.txt.

Usage:  python packaging/build_check.py            (after PyInstaller; run by build.bat)
Exit code 0 only if every required part is in the exe and every forbidden part is absent.
"""

from __future__ import annotations

import fnmatch
import hashlib
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EXE = ROOT / "dist" / "Manager-ist.exe"
FOLDER = ROOT / "dist" / "Manager-ist"  # the same program as a folder: Manager-ist.exe beside _internal
ZIP = ROOT / "dist" / "Manager-ist.zip"  # that folder in one file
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
    # What the program really needs and an over-eager exclude could take away (logic.py: the lock screen's
    # PBKDF2; probe.py: the workers; excel.py, formats.py: zip files); named so that the audit says what is missing
    ("password hash (hashlib.pbkdf2_hmac)", "_hashlib.pyd"),
    ("OpenSSL crypto library of the password hash (no TLS)", "libcrypto-*.dll"),
    ("XML parser", "pyexpat.pyd"),
    ("ctypes (the Win32 calls)", "_ctypes.pyd"),
    ("safe XML reading", "defusedxml.ElementTree"),
    ("zip files (Excel, Word)", "zipfile"),
    ("thread pool of the probe", "concurrent.futures.thread"),
]
# Python modules that must not be inside the exe: sockets and the protocols on top of them, child processes,
# compression that nothing reads, interpreter shells (CLAUDE.md rule 4: no sockets of our own, true by
# absence). A name stands for the module, its submodules and its extension file. The spec excludes them too.
FORBIDDEN_MODULES = (
    "socket", "_socket", "select", "selectors", "socketserver", "http", "urllib.request", "urllib.response",
    "urllib.error", "nturl2path", "ftplib", "netrc", "getpass", "xmlrpc", "email", "quopri",
    "smtplib", "poplib", "imaplib", "telnetlib", "nntplib", "asyncio", "webbrowser",
    "subprocess", "multiprocessing", "_multiprocessing", "concurrent.futures.process",
    "defusedxml.cElementTree", "defusedxml.minidom", "defusedxml.pulldom", "defusedxml.sax",
    "defusedxml.expatbuilder", "defusedxml.expatreader", "defusedxml.xmlrpc", "xml.dom", "xml.sax",
    "bz2", "_bz2", "lzma", "_lzma", "tarfile",
    "code", "codeop", "pdb", "lib2to3", "sqlite3.__main__", "importlib.metadata",
)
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
    *(
        (f"network or child-process code: {name}", pattern)
        for name in FORBIDDEN_MODULES
        for pattern in (name, f"{name}.*", f"{name}.pyd")
    ),
]


def own_modules() -> list[str]:
    """The dotted name of every module of our package, from the source tree: each must be inside the exe."""
    return [
        ".".join(path.relative_to(ROOT).with_suffix("").parts).removesuffix(".__init__")
        for path in sorted((ROOT / "manager_ist").rglob("*.py"))
    ]


def exe_problems(exe: bytes, what: str) -> list[str]:
    """What an antivirus or Windows looks at first in a program file: a packer, and a request for administrator rights."""
    problems = []
    if b"UPX0" in exe[:4096] or b"UPX1" in exe[:4096]:  # the section names, in the PE header
        print(f"  PACKED with UPX: {what}")
        problems.append(f"{what} is packed (UPX)")
    if b'requestedExecutionLevel level="asInvoker"' in exe:  # the manifest inside the exe
        print(f"  ok      {what} runs without administrator rights (asInvoker)")
    else:
        print(f"  NOT asInvoker: {what} would ask Windows for administrator rights")
        problems.append(f"{what} does not run as the invoking user")
    return problems


def audit_folder() -> list[str]:
    """The folder form: the exe beside its _internal folder. It is made of the same lists as the one-file exe
    (the spec's test says so), so the manifest audit above covers its content."""
    exe = FOLDER / EXE.name
    if not exe.is_file() or not (FOLDER / "_internal").is_dir():
        print(f"  MISSING the folder form: {exe} and {FOLDER / '_internal'}")
        return ["the folder form is missing"]
    files = [path for path in sorted(FOLDER.rglob("*")) if path.is_file()]
    print(f"  ok      folder form: {len(files)} files, {sum(path.stat().st_size for path in files) / 1e6:.1f} MB")
    with zipfile.ZipFile(ZIP, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for path in files:
            archive.write(path, f"{FOLDER.name}/{path.relative_to(FOLDER).as_posix()}")
    print(f"  ok      {ZIP.name}: {ZIP.stat().st_size / 1e6:.1f} MB, one top folder {FOLDER.name}/")
    return exe_problems(exe.read_bytes(), f"{FOLDER.name}/{exe.name}")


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
    ours = own_modules()  # the self-test imports what the exe holds: a module that is not in it is found here
    absent = [name for name in ours if name.lower() not in low]
    inside = f"{len(ours) - len(absent)} of {len(ours)} modules of manager_ist are inside"
    print(f"  {'ok     ' if not absent else 'MISSING'} {inside}")
    if absent:
        problems.append("missing modules: " + ", ".join(absent))

    problems += exe_problems(EXE.read_bytes(), EXE.name)
    problems += audit_folder()

    sums = [f"{hashlib.sha256(path.read_bytes()).hexdigest()} *{path.name}" for path in (EXE, ZIP) if path.is_file()]
    (EXE.parent / "SHA256SUMS.txt").write_text("\n".join(sums) + "\n", encoding="ascii")
    print("\n".join(f"  SHA-256 {line}" for line in sums))
    if problems:
        print("AUDIT FAILED: " + "; ".join(problems))
        return 1
    print("AUDIT OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
