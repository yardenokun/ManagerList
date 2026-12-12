"""The program file's name is written in several build files; they must all agree (and carry the Hebrew name).

The program must also run for a user without administrator rights (no elevation, nothing machine-wide)."""

from __future__ import annotations

import ctypes
import importlib.util
import os
import runpy
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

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
    hook = ROOT / "packaging" / "oscheck_hook.py"  # runs in the user's process before the program does
    for path in [*(ROOT / "manager_ist").rglob("*.py"), ROOT / "main.py", hook]:
        text = path.read_text(encoding="utf-8")
        for word in MACHINE_LEVEL:
            assert word not in text, f"{path.name} mentions {word}"


# What PyInstaller hands to the spec on Windows (destination names with backslashes), as far as it matters.
KEPT = [
    ("PySide6\\plugins\\platforms\\qwindows.dll", "BINARY"),
    ("PySide6\\plugins\\platforms\\qoffscreen.dll", "BINARY"),
    ("PySide6\\plugins\\imageformats\\qico.dll", "BINARY"),
    ("PySide6\\plugins\\imageformats\\qsvg.dll", "BINARY"),
    ("PySide6\\plugins\\iconengines\\qsvgicon.dll", "BINARY"),
    ("PySide6\\Qt6Svg.dll", "BINARY"),
    ("_sqlite3.pyd", "EXTENSION"),
    ("sqlite3.dll", "BINARY"),
    ("vcruntime140.dll", "BINARY"),
    ("manager_ist\\resources\\qt_translations\\qtbase_he.qm", "DATA"),  # the program's own: must stay
    ("manager_ist\\resources\\app.ico", "DATA"),
    ("manager_ist\\resources\\icons\\plus.svg", "DATA"),
]
DROPPED = [
    ("PySide6\\opengl32sw.dll", "BINARY"),
    ("PySide6\\plugins\\platforms\\qdirect2d.dll", "BINARY"),
    ("PySide6\\plugins\\generic\\qtuiotouchplugin.dll", "BINARY"),
    ("PySide6\\Qt6Network.dll", "BINARY"),
    ("PySide6\\plugins\\imageformats\\qgif.dll", "BINARY"),
    ("PySide6\\plugins\\imageformats\\qicns.dll", "BINARY"),
    ("PySide6\\plugins\\imageformats\\qjpeg.dll", "BINARY"),
    ("PySide6\\plugins\\imageformats\\qtga.dll", "BINARY"),
    ("PySide6\\plugins\\imageformats\\qtiff.dll", "BINARY"),
    ("PySide6\\plugins\\imageformats\\qwbmp.dll", "BINARY"),
    ("PySide6\\plugins\\imageformats\\qwebp.dll", "BINARY"),
    ("PySide6\\translations\\qt_de.qm", "DATA"),
    ("PySide6\\translations\\qtbase_he.qm", "DATA"),  # Qt's copy of the Hebrew file, not the program's
    ("api-ms-win-core-console-l1-1-0.dll", "BINARY"),
    ("api-ms-win-crt-runtime-l1-1-0.dll", "BINARY"),
    ("ucrtbase.dll", "BINARY"),
]


def slashed(items) -> list[str]:
    """The names as the manifest and the audit write them: forward slashes, sorted."""
    return sorted(item[0].replace("\\", "/") for item in items)


def run_spec(tmp_path: Path, bundle: list[tuple[str, str]]) -> SimpleNamespace:
    """Runs packaging/Manager-ist.spec against a fake PyInstaller that holds `bundle`, in a scratch folder
    (the spec writes build/bundle_manifest.txt next to its folder). Returns what the spec built and wrote."""
    built = SimpleNamespace(analysis=None, exe=None)

    class Analysis:
        def __init__(self, scripts, **kwargs):
            self.kwargs = kwargs
            self.scripts = []
            self.binaries = [(name, "C:/src/" + name, kind) for name, kind in bundle if kind != "DATA"]
            self.datas = [(name, "C:/src/" + name, kind) for name, kind in bundle if kind == "DATA"]
            self.pure = [("openpyxl.cell.cell", "C:/src/cell.py", "PYMODULE")]
            built.analysis = self

    def exe(*args, **kwargs):
        built.exe = args

    scope = {"SPECPATH": str(tmp_path / "packaging"), "Analysis": Analysis, "PYZ": lambda pure: pure,
             "EXE": exe}  # fmt: skip
    spec = ROOT / "packaging" / "Manager-ist.spec"
    exec(compile(spec.read_text(encoding="utf-8"), str(spec), "exec"), scope)
    built.manifest = (tmp_path / "build" / "bundle_manifest.txt").read_text(encoding="utf-8").splitlines()
    return built


def test_the_spec_drops_what_the_program_never_loads_and_keeps_what_it_does(tmp_path):
    """A one-file exe unpacks and virus-scans every bundled file at every start: the spec filters them."""
    built = run_spec(tmp_path, [*KEPT, *DROPPED])
    assert built.manifest == sorted([*slashed(KEPT), "openpyxl.cell.cell"])
    _pyz, _scripts, binaries, datas, *_ = built.exe  # the exe is made of the filtered lists
    assert slashed((*binaries, *datas)) == slashed(KEPT)


def test_the_spec_registers_the_old_windows_hook_and_the_file_exists(tmp_path):
    hooks = run_spec(tmp_path, KEPT).analysis.kwargs["runtime_hooks"]
    assert [Path(hook).relative_to(tmp_path) for hook in hooks] == [Path("packaging", "oscheck_hook.py")]
    assert (ROOT / "packaging" / "oscheck_hook.py").is_file()


@pytest.fixture
def audit(tmp_path, monkeypatch, capsys):
    """Runs packaging/build_check.py on a manifest of the given names; returns (exit code, its report)."""
    module_spec = importlib.util.spec_from_file_location("build_check", ROOT / "packaging" / "build_check.py")
    build_check = importlib.util.module_from_spec(module_spec)
    module_spec.loader.exec_module(build_check)
    exe = tmp_path / "Manager-ist.exe"
    exe.write_bytes(b'... requestedExecutionLevel level="asInvoker" ...')
    monkeypatch.setattr(build_check, "EXE", exe)
    monkeypatch.setattr(build_check, "MANIFEST", tmp_path / "manifest.txt")

    def run(names: list[str]) -> tuple[int, str]:
        (tmp_path / "manifest.txt").write_text("\n".join(names), encoding="utf-8")
        return build_check.main(), capsys.readouterr().out

    return run


def test_the_bundle_audit_accepts_the_filtered_bundle_and_names_every_part_the_filter_drops(tmp_path, audit):
    """The audit stops a rebuild, or a PyInstaller upgrade that renames its entries and so turns the spec's
    filter into a silent no-op, from bringing the parts back: the fake bundle passes after the filter and
    fails before it."""
    code, report = audit(run_spec(tmp_path, [*KEPT, *DROPPED]).manifest)
    assert code == 0 and "AUDIT OK" in report
    code, report = audit([*slashed([*KEPT, *DROPPED]), "openpyxl.cell.cell"])
    assert code == 1
    for part in ("pyside6/opengl32sw.dll", "pyside6/translations/qt_de.qm", "platforms/qdirect2d.dll",
                 "imageformats/qjpeg.dll", "imageformats/qgif.dll", "imageformats/qicns.dll",
                 "imageformats/qtga.dll", "imageformats/qtiff.dll", "imageformats/qwbmp.dll",
                 "imageformats/qwebp.dll", "api-ms-win-core-console-l1-1-0.dll", "ucrtbase.dll"):  # fmt: skip
        assert part in report
    assert "qt_translations" not in report  # the program's own Hebrew file is not Qt's


def test_the_bundle_audit_requires_the_icon_image_plugin(tmp_path, audit):
    names = [name for name in run_spec(tmp_path, KEPT).manifest if not name.endswith("qico.dll")]
    code, report = audit(names)
    assert code == 1 and "MISSING Qt ICO image plugin" in report


class FakeWindows:
    """Stands in for sys.getwindowsversion and ctypes.windll while the runtime hook runs."""

    def __init__(self, monkeypatch, build: int):
        self.boxes = []
        user32 = SimpleNamespace(MessageBoxW=lambda *args: self.boxes.append(args))
        version = SimpleNamespace(platform_version=(10, 0, build))
        monkeypatch.setattr(sys, "getwindowsversion", lambda: version, raising=False)
        monkeypatch.setattr(ctypes, "windll", SimpleNamespace(user32=user32), raising=False)


HOOK = ROOT / "packaging" / "oscheck_hook.py"


@pytest.mark.parametrize("build", [10240, 14393, 15063, 16298])  # 1507, 1607, 1703 and one below the floor
def test_the_hook_explains_in_hebrew_and_exits_on_a_windows_below_the_loader_floor(monkeypatch, build):
    windows = FakeWindows(monkeypatch, build)
    with pytest.raises(SystemExit) as stop:
        runpy.run_path(str(HOOK))
    assert stop.value.code == 1
    [(owner, text, title, flags)] = windows.boxes
    assert owner is None and title == APP_NAME
    assert "Windows 10" in text and "1809" in text and "Windows 11" in text and "winver" in text
    assert flags & 0x10 and flags & 0x10000  # error icon, in front of the other windows
    assert flags & 0x80000 and flags & 0x100000  # Hebrew: aligned right and read right to left


@pytest.mark.parametrize("build", [16299, 17763, 19045, 26100])  # 1709 (the floor), 1809, 22H2, Windows 11
def test_the_hook_lets_a_supported_windows_through_silently(monkeypatch, build):
    windows = FakeWindows(monkeypatch, build)
    runpy.run_path(str(HOOK))
    assert windows.boxes == []


def test_the_hook_does_not_import_ctypes_on_the_normal_path():
    """Every start pays for the hook, so on a supported Windows it is one comparison and nothing else."""
    code = (
        "import runpy, sys\n"
        "from types import SimpleNamespace\n"
        "sys.getwindowsversion = lambda: SimpleNamespace(platform_version=(10, 0, 19045))\n"
        f"runpy.run_path({str(HOOK)!r})\n"
        "print('ctypes' in sys.modules)\n"
    )
    run = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, encoding="utf-8",
                         timeout=60)  # fmt: skip
    assert run.returncode == 0, run.stderr[-1500:]
    assert run.stdout.strip() == "False"
