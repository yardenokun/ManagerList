"""Build dist/Manager-ist-embedded.zip: the program as plain .py files, the official Python "embeddable package" (its
programs are signed by the Python Software Foundation) and the three libraries, started by a one-line Manager-ist.bat.
It holds no exe or dll of ours and no PyInstaller bootloader: for a gate that holds an unknown Manager-ist.exe.

Usage:  uv run python packaging/make_embedded.py      (needs the internet once, for python.org, and curl.exe)
"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BUILD = ROOT / "build" / "embedded"
PACKAGE = BUILD / "Manager-ist"
ZIP = ROOT / "dist" / "Manager-ist-embedded.zip"
EMBED_URL = "https://www.python.org/ftp/python/3.12.10/python-3.12.10-embed-amd64.zip"
EMBED_SHA256 = "4acbed6dd1c744b0376e3b1cf57ce906f9dc9e95e68824584c8099a63025a3c3"  # of the file python.org serves
LAUNCHER = '@echo off\r\nstart "" "%~dp0python\\pythonw.exe" "%~dp0app\\main.py" %*\r\n'

# Network-capable and unused parts of the Python package (nothing of the program imports them; the self-test
# checks that no network module is loaded)
DROP_FROM_PYTHON = (
    "_socket.pyd", "select.pyd", "_ssl.pyd", "libssl-3.dll", "_asyncio.pyd", "_overlapped.pyd",
    "_multiprocessing.pyd", "_bz2.pyd", "_lzma.pyd", "winsound.pyd", "_msi.pyd",
)
# What the program loads of PySide6 and shiboken6 (the same parts as the PyInstaller build keeps, see its spec);
# everything else in the wheels (Qt Quick, Qml, Network, tools, .pyi files, translations ...) is removed
KEEP_PYSIDE = {
    "pyside6": (
        "__init__.py", "_config.py", "_git_pyside_version.py", "QtCore.pyd", "QtGui.pyd", "QtWidgets.pyd",
        "QtSvg.pyd", "Qt6Core.dll", "Qt6Gui.dll", "Qt6Widgets.dll", "Qt6Svg.dll", "pyside6.abi3.dll",
        "plugins/platforms/qwindows.dll", "plugins/platforms/qoffscreen.dll", "plugins/platforms/qminimal.dll",
        "plugins/styles/qmodernwindowsstyle.dll", "plugins/imageformats/qico.dll",
        "plugins/imageformats/qsvg.dll", "plugins/iconengines/qsvgicon.dll",
    ),
    "shiboken6": (
        "__init__.py", "_config.py", "_git_shiboken_module_version.py", "Shiboken.pyd", "shiboken6.abi3.dll",
        "msvcp140.dll", "msvcp140_1.dll", "msvcp140_2.dll", "vcruntime140.dll", "vcruntime140_1.dll",
    ),
}


def run(*command: str | Path) -> None:
    subprocess.run([str(part) for part in command], check=True, cwd=ROOT)  # noqa: S603 - our own build tools


def build_pc_traces(folder: Path) -> list[str]:
    """The files under `folder` that contain the path of this checkout or of the user's folder (a public file must
    not carry the name of whoever built it), in either slash direction, in any letter case."""
    needles = [str(path).lower() for path in (ROOT, Path.home())]
    needles += [needle.replace("\\", "/") for needle in needles]
    found = []
    for path in folder.rglob("*"):
        if path.is_file():
            text = path.read_bytes().lower()
            if any(needle.encode() in text or needle.encode("utf-16-le") in text for needle in needles):
                found.append(path.relative_to(folder).as_posix())
    return found


def prune(libs: Path) -> None:
    """Removes from libs/<package> every file that is not in KEEP_PYSIDE, and empty folders; and the scripts."""
    shutil.rmtree(libs / "bin", ignore_errors=True)  # pyside6-designer.exe and the other tools of the wheel
    for package, keep in KEEP_PYSIDE.items():
        wanted = {name.lower() for name in keep}
        root = libs / ("PySide6" if package == "pyside6" else package)
        for path in sorted(root.rglob("*"), reverse=True):
            relative = path.relative_to(root).as_posix().lower()
            if path.is_file() and relative not in wanted:
                path.unlink()
            elif path.is_dir() and not any(path.iterdir()):
                path.rmdir()


def main() -> int:
    shutil.rmtree(BUILD, ignore_errors=True)
    python, libs, app = PACKAGE / "python", PACKAGE / "libs", PACKAGE / "app"
    cached = ROOT / "build" / "python-embed.zip"
    cached.parent.mkdir(exist_ok=True)
    if not cached.exists():
        run("curl.exe", "-sSL", "--fail", "-o", cached, EMBED_URL)
    if hashlib.sha256(cached.read_bytes()).hexdigest() != EMBED_SHA256:
        cached.unlink()
        print("The Python package is not the one this script was written for.")
        return 1
    with zipfile.ZipFile(cached) as source:
        source.extractall(python)
    for name in DROP_FROM_PYTHON:
        (python / name).unlink()
    (python / "python312._pth").write_text("python312.zip\n.\n..\\app\n..\\libs\n", encoding="ascii")

    requirements = BUILD / "requirements.txt"
    BUILD.mkdir(parents=True, exist_ok=True)
    run("uv", "export", "--frozen", "--no-dev", "--no-hashes", "--no-emit-project", "-o", requirements)
    run("uv", "pip", "install", "--target", libs, "--python-version", "3.12", "--python-platform", "windows",
        "--no-deps", "-r", requirements)
    prune(libs)

    shutil.copytree(ROOT / "manager_ist", app / "manager_ist", ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copy2(ROOT / "main.py", app / "main.py")
    # compiled once here, by the interpreter that will run them, and never checked again: a start does not compile.
    # -d: the path stored in a .pyc is "app\\..." and not the folder of this PC
    for folder in (app, libs):
        run(python / "python.exe", "-m", "compileall", "-q", "--invalidation-mode", "unchecked-hash",
            "-d", folder.name, folder)
    if leaks := build_pc_traces(PACKAGE):
        print("The package holds a trace of this PC:", *leaks[:5], sep="\n  ")
        return 1
    (PACKAGE / "Manager-ist.bat").write_bytes(LAUNCHER.encode("ascii"))

    ZIP.parent.mkdir(exist_ok=True)
    ZIP.unlink(missing_ok=True)
    with zipfile.ZipFile(ZIP, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(PACKAGE.rglob("*")):
            if path.is_file():
                archive.write(path, "Manager-ist/" + path.relative_to(PACKAGE).as_posix())
    print(f"{ZIP}: {ZIP.stat().st_size:,} bytes, sha256 {hashlib.sha256(ZIP.read_bytes()).hexdigest()}")
    return 0


if __name__ == "__main__":
    os.environ.setdefault("UV_SYSTEM_CERTS", "1")
    sys.exit(main())
