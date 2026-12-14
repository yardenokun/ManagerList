"""The program file's name is written in several build files; they must all agree (and carry the Hebrew name).

The program must also run for a user without administrator rights (no elevation, nothing machine-wide)."""

from __future__ import annotations

import ast
import ctypes
import hashlib
import importlib.util
import os
import runpy
import shutil
import subprocess
import sys
import zipfile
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
    this finds it before a build does. Both checks are the self-test's own, in the order it runs them."""
    code = (
        "from manager_ist import selftest\n"
        "print(selftest._check_every_module_imports(None))\n"
        "print(selftest._check_no_network_code(None))\n"
    )
    env = {**os.environ, "PYTHONPATH": str(ROOT), "QT_QPA_PLATFORM": "offscreen", "PYTHONIOENCODING": "utf-8"}
    run = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True, encoding="utf-8",
                         timeout=120)  # fmt: skip
    assert run.returncode == 0, run.stderr[-1500:]
    assert "modules of manager_ist imported" in run.stdout
    assert "no network modules loaded" in run.stdout


def test_the_self_test_imports_everything_before_it_looks_for_network_modules():
    from manager_ist import selftest

    assert [name for name, _check in selftest.CHECKS][-2:] == ["every-module-imports", "no-network"]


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


def test_the_program_opens_no_file_only_folders_through_one_call():
    """Version 1.1.2: `os.startfile` is called in one place, `widgets._open`, which only ever gets a folder; the Qt
    desktop services (which open a file by its default program) are not used anywhere."""
    calls = []
    for path in [*(ROOT / "manager_ist").rglob("*.py"), ROOT / "main.py"]:
        text = path.read_text(encoding="utf-8")
        assert "QDesktopServices" not in text and "openUrl" not in text, path.name
        if "startfile" in text:
            calls.append(path.name)
    assert calls == ["widgets.py"]
    widgets = (ROOT / "manager_ist" / "ui" / "widgets.py").read_text(encoding="utf-8")
    assert widgets.count("os.startfile(") == 1 and "def open_file" not in widgets and "_PROGRAMS" not in widgets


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
    ("_hashlib.pyd", "EXTENSION"),  # the lock screen's PBKDF2, and the OpenSSL library it needs
    ("libcrypto-3-x64.dll", "BINARY"),
    ("pyexpat.pyd", "EXTENSION"),
    ("_ctypes.pyd", "EXTENSION"),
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


def load_build_check():
    """packaging/build_check.py as a module (it is a script, not a package)."""
    module_spec = importlib.util.spec_from_file_location("build_check", ROOT / "packaging" / "build_check.py")
    build_check = importlib.util.module_from_spec(module_spec)
    module_spec.loader.exec_module(build_check)
    return build_check


# The compiled Python modules of a bundle: every module of our package, and the parts of the libraries that the
# audit requires (the manifest lists them by their dotted names).
PURE = [*load_build_check().own_modules(), "openpyxl.cell.cell", "defusedxml.ElementTree", "zipfile",
        "concurrent.futures.thread"]  # fmt: skip


def slashed(items) -> list[str]:
    """The names as the manifest and the audit write them: forward slashes, sorted."""
    return sorted(item[0].replace("\\", "/") for item in items)


def run_spec(tmp_path: Path, bundle: list[tuple[str, str]], pure: list[str] = PURE) -> SimpleNamespace:
    """Runs packaging/Manager-ist.spec against a fake PyInstaller that holds `bundle`, in a scratch folder
    (the spec writes build/bundle_manifest.txt next to its folder). Returns what the spec built and wrote."""
    built = SimpleNamespace(analysis=None, exe=None, folder_exe=None, folder=None)

    class Analysis:
        def __init__(self, scripts, **kwargs):
            self.kwargs = kwargs
            self.scripts = []
            self.binaries = [(name, "C:/src/" + name, kind) for name, kind in bundle if kind != "DATA"]
            self.datas = [(name, "C:/src/" + name, kind) for name, kind in bundle if kind == "DATA"]
            self.pure = [(name, f"C:/src/{name}.py", "PYMODULE") for name in pure]
            built.analysis = self

    def exe(*args, **kwargs):
        if kwargs.get("exclude_binaries"):  # the second one: the program as a folder
            built.folder_exe = args
            built.folder_exe_options = kwargs
        else:
            built.exe = args
            built.exe_options = kwargs

    def collect(*args, **kwargs):
        built.folder = args
        built.folder_options = kwargs

    scope = {"SPECPATH": str(tmp_path / "packaging"), "Analysis": Analysis, "PYZ": lambda pure: pure,
             "EXE": exe, "COLLECT": collect}  # fmt: skip
    spec = ROOT / "packaging" / "Manager-ist.spec"
    exec(compile(spec.read_text(encoding="utf-8"), str(spec), "exec"), scope)
    built.manifest = (tmp_path / "build" / "bundle_manifest.txt").read_text(encoding="utf-8").splitlines()
    return built


def test_the_spec_drops_what_the_program_never_loads_and_keeps_what_it_does(tmp_path):
    """A one-file exe unpacks and virus-scans every bundled file at every start: the spec filters them."""
    built = run_spec(tmp_path, [*KEPT, *DROPPED])
    assert built.manifest == sorted([*slashed(KEPT), *PURE])
    _pyz, _scripts, binaries, datas, *_ = built.exe  # the exe is made of the filtered lists
    assert slashed((*binaries, *datas)) == slashed(KEPT)
    _exe, folder_binaries, folder_datas = built.folder  # and so is the folder: the same program, the same audit
    assert slashed((*folder_binaries, *folder_datas)) == slashed(KEPT)
    assert built.folder_exe[2] == [] and built.folder_options["name"] == "Manager-ist"


def test_the_folder_exe_and_the_one_file_exe_are_built_with_the_same_options(tmp_path):
    built = run_spec(tmp_path, KEPT)
    options = {key: value for key, value in built.folder_exe_options.items() if key != "exclude_binaries"}
    assert options == built.exe_options and built.folder_options["upx"] is False and built.folder_options["strip"] is False


def test_the_exe_is_not_packed_has_no_console_window_and_carries_its_icon_and_version(tmp_path):
    """A packer (UPX) and a console window are what antivirus and sandbox rules look at first."""
    options = run_spec(tmp_path, KEPT).exe_options
    assert options["upx"] is False and options["strip"] is False and options["console"] is False
    assert Path(options["icon"]).name == "app.ico" and Path(options["version"]).name == "version_info.txt"
    assert "upx_exclude" not in options and "uac_admin" not in options


def test_the_spec_registers_the_old_windows_hook_and_the_file_exists(tmp_path):
    hooks = run_spec(tmp_path, KEPT).analysis.kwargs["runtime_hooks"]
    assert [Path(hook).relative_to(tmp_path) for hook in hooks] == [Path("packaging", "oscheck_hook.py")]
    assert (ROOT / "packaging" / "oscheck_hook.py").is_file()


@pytest.fixture
def audit(tmp_path, monkeypatch, capsys):
    """Runs packaging/build_check.py on a manifest of the given names; returns (exit code, its report)."""
    build_check = load_build_check()
    exe = tmp_path / "Manager-ist.exe"
    exe.write_bytes(b'... requestedExecutionLevel level="asInvoker" ...')
    folder = tmp_path / "Manager-ist"  # the folder form: the exe (a bootloader) beside _internal
    (folder / "_internal" / "PySide6").mkdir(parents=True)
    (folder / "Manager-ist.exe").write_bytes(exe.read_bytes())
    (folder / "_internal" / "PySide6" / "Qt6Core.dll").write_bytes(b"dll")
    monkeypatch.setattr(build_check, "EXE", exe)
    monkeypatch.setattr(build_check, "FOLDER", folder)
    monkeypatch.setattr(build_check, "ZIP", tmp_path / "Manager-ist.zip")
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
    code, report = audit([*slashed([*KEPT, *DROPPED]), *PURE])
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


# ----------------------------------------------------------------------------- no sockets, no child processes

# What the program imports and really needs, whatever else is excluded: the modules of the lock screen's PBKDF2,
# the Excel and Word files (zip, XML), the probe's thread pool and Win32 calls, the self-test's module walk.
NEEDED = [
    "hashlib", "_hashlib", "hmac", "secrets", "random", "zipfile", "shutil", "tempfile", "mimetypes", "urllib.parse",
    "concurrent.futures", "concurrent.futures.thread", "queue", "_queue", "threading", "logging", "signal", "argparse",
    "xml.etree.ElementTree", "_elementtree", "xml.parsers.expat", "pyexpat", "defusedxml", "defusedxml.ElementTree",
    "defusedxml.common", "et_xmlfile", "openpyxl", "decimal", "_decimal", "ctypes", "ctypes.wintypes", "_ctypes",
    "sqlite3", "sqlite3.dbapi2", "_sqlite3", "pkgutil", "importlib.util", "inspect", "json", "html", "unicodedata",
]  # fmt: skip


def excluded(name: str, excludes: list[str]) -> bool:
    """PyInstaller excludes a module together with its submodules."""
    return any(name == entry or name.startswith(entry + ".") for entry in excludes)


def test_the_spec_excludes_every_module_the_audit_forbids_and_nothing_the_program_needs(tmp_path):
    excludes = run_spec(tmp_path, KEPT).analysis.kwargs["excludes"]
    forbidden = load_build_check().FORBIDDEN_MODULES
    assert [name for name in forbidden if not excluded(name, excludes)] == []
    assert [name for name in NEEDED if excluded(name, excludes)] == []
    assert not set(NEEDED) & set(forbidden)
    assert {"socket", "_socket", "select", "subprocess", "multiprocessing", "http", "ssl", "_ssl"} <= set(excludes)


def test_no_import_of_our_code_names_an_excluded_module_not_even_inside_a_function(tmp_path):
    """The exe's import check loads the top-level imports only and the suite runs where `socket` exists, so a
    delayed `import subprocess` would raise ModuleNotFoundError only when a user reaches it in the exe."""
    excludes = run_spec(tmp_path, KEPT).analysis.kwargs["excludes"]
    sources = [*sorted((ROOT / "manager_ist").rglob("*.py")), ROOT / "main.py", ROOT / "packaging" / "oscheck_hook.py"]
    assert len(sources) > 30
    found = []
    for path in sources:
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
                names = [node.module, *(f"{node.module}.{alias.name}" for alias in node.names)]
            else:
                continue
            found += [f"{path.relative_to(ROOT)}:{node.lineno} {name}" for name in names if excluded(name, excludes)]
    assert found == []


def test_the_bundle_audit_rejects_a_socket_extension(tmp_path, audit):
    """The one-line proof of "no sockets of our own": the audit that build.bat runs fails on _socket.pyd."""
    manifest = run_spec(tmp_path, KEPT).manifest
    assert audit(manifest)[0] == 0
    code, report = audit([*manifest, "_socket.pyd"])
    assert code == 1
    assert "FORBIDDEN network or child-process code: _socket: _socket.pyd" in report
    assert "AUDIT FAILED" in report


@pytest.mark.parametrize("name", load_build_check().FORBIDDEN_MODULES)
def test_the_bundle_audit_rejects_each_forbidden_module_its_submodules_and_its_extension(tmp_path, audit, name):
    manifest = run_spec(tmp_path, KEPT).manifest
    for part in (name, f"{name}.something", f"{name}.pyd"):
        code, report = audit([*manifest, part])  # the audit writes names in lower case
        assert code == 1 and f"network or child-process code: {name}: {part.lower()}" in report, (part, report)


def test_the_bundle_audit_does_not_mistake_a_needed_module_for_a_forbidden_one(tmp_path, audit):
    """The patterns are exact names: `code` must not hit `codecs`, `http` must not hit `html`, `select` not `selectors_x`."""
    manifest = [*run_spec(tmp_path, KEPT).manifest, "codecs", "html", "html.entities", "selectx.pyd", "emailer"]
    assert audit(manifest)[0] == 0


@pytest.mark.parametrize("missing", ["_hashlib.pyd", "libcrypto-3-x64.dll", "pyexpat.pyd", "_ctypes.pyd",
                                     "defusedxml.ElementTree", "zipfile", "concurrent.futures.thread"])  # fmt: skip
def test_the_bundle_audit_names_a_needed_part_that_an_exclude_took_away(tmp_path, audit, missing):
    names = [name for name in run_spec(tmp_path, KEPT).manifest if name != missing]
    code, report = audit(names)
    assert code == 1 and "MISSING" in report and "AUDIT FAILED" in report


def test_the_bundle_audit_names_a_module_of_our_package_that_the_build_left_out(tmp_path, audit):
    """The self-test imports what the exe holds, so a module that never got into it is the audit's to find."""
    names = [name for name in run_spec(tmp_path, KEPT).manifest if name != "manager_ist.ui.excel_ui"]
    code, report = audit(names)
    total = len(load_build_check().own_modules())
    assert code == 1 and f"MISSING {total - 1} of {total} modules of manager_ist are inside" in report
    assert "missing modules: manager_ist.ui.excel_ui" in report


def test_the_audit_zips_the_folder_form_and_checksums_both_files(tmp_path, audit):
    code, report = audit(run_spec(tmp_path, KEPT).manifest)
    assert code == 0 and "folder form: 2 files" in report
    with zipfile.ZipFile(tmp_path / "Manager-ist.zip") as archive:  # one top folder, the way a user unzips it
        assert sorted(archive.namelist()) == ["Manager-ist/Manager-ist.exe", "Manager-ist/_internal/PySide6/Qt6Core.dll"]
    sums = (tmp_path / "SHA256SUMS.txt").read_text(encoding="ascii").splitlines()
    assert [line.split(" *")[1] for line in sums] == ["Manager-ist.exe", "Manager-ist.zip"]
    for line in sums:
        digest, name = line.split(" *")
        assert hashlib.sha256((tmp_path / name).read_bytes()).hexdigest() == digest


def test_the_audit_fails_when_the_folder_form_is_missing_or_packed(tmp_path, audit):
    manifest = run_spec(tmp_path, KEPT).manifest
    folder_exe = tmp_path / "Manager-ist" / "Manager-ist.exe"
    folder_exe.write_bytes(b"MZ" + bytes(60) + b".UPX0\0\0\0" + b'requestedExecutionLevel level="asInvoker"')
    code, report = audit(manifest)
    assert code == 1 and "PACKED with UPX: Manager-ist/Manager-ist.exe" in report
    shutil.rmtree(tmp_path / "Manager-ist" / "_internal")
    code, report = audit(manifest)
    assert code == 1 and "MISSING the folder form" in report


def test_the_bundle_audit_rejects_a_packed_exe(tmp_path, audit):
    manifest = run_spec(tmp_path, KEPT).manifest
    exe = tmp_path / "Manager-ist.exe"
    exe.write_bytes(b"MZ" + bytes(60) + b".UPX0\0\0\0.UPX1\0\0\0" + bytes(200) + b'requestedExecutionLevel level="asInvoker"')
    code, report = audit(manifest)
    assert code == 1 and "PACKED with UPX" in report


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


def test_the_embedded_package_keeps_only_what_the_program_loads_and_no_tool_exe(tmp_path):
    spec = importlib.util.spec_from_file_location("make_embedded", ROOT / "packaging" / "make_embedded.py")
    make_embedded = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(make_embedded)
    pyside = tmp_path / "PySide6"
    for name in (*make_embedded.KEEP_PYSIDE["pyside6"], "Qt6Network.dll", "QtCore.pyi", "plugins/generic/x.dll"):
        (pyside / name).parent.mkdir(parents=True, exist_ok=True)
        (pyside / name).write_bytes(b"x")
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "pyside6-designer.exe").write_bytes(b"x")
    shiboken = tmp_path / "shiboken6"
    shiboken.mkdir()
    for name in (*make_embedded.KEEP_PYSIDE["shiboken6"], "vcamp140.dll"):
        (shiboken / name).write_bytes(b"x")
    make_embedded.prune(tmp_path)
    kept = sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*") if p.is_file())
    wanted = sorted(
        [f"PySide6/{n}" for n in make_embedded.KEEP_PYSIDE["pyside6"]]
        + [f"shiboken6/{n}" for n in make_embedded.KEEP_PYSIDE["shiboken6"]]
    )
    assert kept == wanted and not (tmp_path / "bin").exists() and not (pyside / "plugins" / "generic").exists()
    assert not any(name.endswith(".exe") for name in kept)
    assert make_embedded.build_pc_traces(tmp_path) == []
    (shiboken / "__init__.py").write_bytes(str(make_embedded.ROOT).encode())
    assert make_embedded.build_pc_traces(tmp_path) == ["shiboken6/__init__.py"]  # a path of this PC is found
