"""The program file's name is written in several build files; they must all agree (and carry the Hebrew name).

The program must also run for a user without administrator rights (no elevation, nothing machine-wide)."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from manager_ist import APP_NAME, VERSION

ROOT = Path(__file__).resolve().parent.parent
EXE = "Manager-ist.exe"


def read(*parts: str) -> str:
    return ROOT.joinpath(*parts).read_text(encoding="utf-8")


def test_every_build_file_names_the_same_program_file():
    spec_path = ROOT / "packaging" / "Manager-ist.spec"
    assert spec_path.is_file()
    files = {
        "spec": read("packaging", "Manager-ist.spec"),
        "build.bat": read("build.bat"),
        "build_check.py": read("packaging", "build_check.py"),
        "version_info.txt": read("packaging", "version_info.txt"),
    }
    assert 'name="Manager-ist"' in files["spec"]
    assert "packaging\\Manager-ist.spec" in files["build.bat"] and f"dist\\{EXE}" in files["build.bat"]
    assert f'ROOT / "dist" / "{EXE}"' in files["build_check.py"]
    assert f"'OriginalFilename', '{EXE}'" in files["version_info.txt"]
    assert "'InternalName', 'Manager-ist'" in files["version_info.txt"]
    for name, text in files.items():
        assert "ResearchManager.exe" not in text, name


def test_the_file_properties_carry_the_hebrew_product_name_and_the_version():
    version = read("packaging", "version_info.txt")
    assert f"'ProductName', '{APP_NAME}'" in version
    assert f"'FileDescription', '{APP_NAME} - " in version
    assert f"'FileVersion', '{VERSION}'" in version and f"'ProductVersion', '{VERSION}'" in version


# Anything that writes outside the user's own folders or asks Windows for elevation.
MACHINE_LEVEL = ("winreg", "HKEY_LOCAL_MACHINE", "HKLM", "ProgramFiles", "PROGRAMDATA", "runas", "ShellExecute", "QSettings")


def test_importing_every_module_loads_no_network_code():
    """The exe's self-test fails when a network module is loaded (an `import xml.sax.saxutils` once did that);
    this finds it before a build does. The check is the self-test's own."""
    code = (
        "import importlib, pkgutil, manager_ist\n"
        "for module in pkgutil.walk_packages(manager_ist.__path__, 'manager_ist.'):\n"
        "    importlib.import_module(module.name)\n"
        "from manager_ist import selftest\n"
        "print(selftest._check_no_network_code(None))\n"
    )
    env = {**os.environ, "PYTHONPATH": str(ROOT), "QT_QPA_PLATFORM": "offscreen", "PYTHONIOENCODING": "utf-8"}
    run = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True, encoding="utf-8",
                         timeout=120)  # fmt: skip
    assert run.returncode == 0, run.stderr[-1500:]
    assert "no network modules loaded" in run.stdout


def test_the_exe_never_asks_for_administrator_rights():
    spec = read("packaging", "Manager-ist.spec")
    assert "uac_admin" not in spec and "uac_uiaccess" not in spec  # PyInstaller's default is asInvoker
    assert 'requestedExecutionLevel level="asInvoker"' in read("packaging", "build_check.py")  # audited per build


def test_the_program_code_uses_nothing_that_needs_administrator_rights():
    for path in [*(ROOT / "manager_ist").rglob("*.py"), ROOT / "main.py"]:
        text = path.read_text(encoding="utf-8")
        for word in MACHINE_LEVEL:
            assert word not in text, f"{path.name} mentions {word}"
