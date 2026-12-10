"""The program file's name is written in several build files; they must all agree (and carry the Hebrew name)."""

from __future__ import annotations

from pathlib import Path

from researchmanager import APP_NAME, VERSION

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
