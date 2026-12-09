"""Audit a built dist folder: required parts present, forbidden parts absent, then write SHA256SUMS.txt.

Usage:  python packaging/build_check.py dist/ResearchManager
Exit code 0 only if every required item is present and every forbidden item is absent.
"""

from __future__ import annotations

import fnmatch
import hashlib
import sys
from pathlib import Path

# (label, glob matched against the path relative to the dist folder, forward slashes, case-insensitive)
REQUIRED = [
    ("application executable", "ResearchManager.exe"),
    ("Qt Windows platform plugin", "*/platforms/qwindows.dll"),
    ("Qt SVG library (icons)", "*/Qt6Svg.dll"),
    ("SQLite module", "*/_sqlite3.pyd"),
    ("SQLite library", "*/sqlite3.dll"),
    ("Qt Hebrew translation", "*/researchmanager/resources/qt_translations/qtbase_he.qm"),
    ("application icon", "*/researchmanager/resources/app.ico"),
    ("bundled Hebrew font", "*/researchmanager/resources/fonts/NotoSansHebrew-Regular.ttf"),
    ("font license (OFL)", "*/researchmanager/resources/fonts/OFL_NotoSansHebrew.txt"),
    ("icon set", "*/researchmanager/resources/icons/folder.svg"),
]
FORBIDDEN = [
    ("Qt network stack", "*/Qt6Network*"),
    ("Qt network plugins", "*/plugins/networkinformation/*"),
    ("Qt TLS plugins", "*/plugins/tls/*"),
    ("TLS (Python ssl)", "*/_ssl.pyd"),
    ("TLS library", "*/libssl-*.dll"),
    ("Qt Charts (GPL)", "*/Qt6Charts*"),
    ("Qt Graphs (GPL)", "*/Qt6Graphs*"),
    ("Qt Data Visualization (GPL)", "*/Qt6DataVisualization*"),
    ("QML / Quick", "*/Qt6Qml*"),
    ("QML / Quick", "*/Qt6Quick*"),
    ("Qt WebEngine", "*/Qt6WebEngine*"),
    ("Qt PDF", "*/Qt6Pdf*"),
    ("Qt SQL", "*/Qt6Sql*"),
    ("Tk / Tcl", "*/_tkinter.pyd"),
    ("Tk / Tcl", "*/tcl*/*"),
    ("test databases or backups", "*.rmdb"),
    ("test databases or backups", "*.rmbak"),
    ("pytest", "*/_pytest/*"),
]
MIN_ICONS = 90


def relative_files(root: Path) -> list[str]:
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())


def matches(files: list[str], pattern: str) -> list[str]:
    pattern = pattern.lower()
    return [f for f in files if fnmatch.fnmatchcase(f.lower(), pattern) or fnmatch.fnmatchcase("/" + f.lower(), pattern)]


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(__doc__)
        return 2
    root = Path(argv[1]).resolve()
    if not root.is_dir():
        print(f"ERROR: {root} is not a folder")
        return 2
    files = relative_files(root)
    problems: list[str] = []

    print(f"Bundle audit: {root}  ({len(files)} files)")
    for label, pattern in REQUIRED:
        found = matches(files, pattern)
        print(f"  [{'OK' if found else 'MISSING':7}] required  {label}")
        if not found:
            problems.append(f"missing: {label} ({pattern})")
    icons = [f for f in files if f.lower().endswith(".svg") and "/resources/icons/" in f.lower()]
    if len(icons) < MIN_ICONS:
        problems.append(f"only {len(icons)} icons bundled (expected >= {MIN_ICONS})")
    print(f"  [{'OK' if len(icons) >= MIN_ICONS else 'MISSING':7}] required  {len(icons)} icons")
    for label, pattern in FORBIDDEN:
        found = matches(files, pattern)
        print(f"  [{'FOUND' if found else 'absent':7}] forbidden {label}")
        if found:
            problems.append(f"forbidden present: {label}: {found[:3]}")

    total = sum((root / f).stat().st_size for f in files)
    print(f"  size: {total / 1048576:.1f} MiB")
    sums = root.parent / "SHA256SUMS.txt"
    lines = [f"{sha256(root / f)} *{root.name}/{f}" for f in files]
    sums.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    print(f"  wrote {sums} ({len(lines)} entries)")

    if problems:
        print("\nAUDIT FAILED:")
        for problem in problems:
            print("  -", problem)
        return 1
    print("\nAUDIT OK")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
