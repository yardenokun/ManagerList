"""Path classification (mock: Windows API replaced) and Windows name rules (pure)."""

from __future__ import annotations

import pytest

from researchmanager.services import pathsafety as ps
from researchmanager.services.pathsafety import PathClass


class FakeWin:
    def __init__(self, devices: dict[str, str], types: dict[str, int]):
        self.devices, self.types = devices, types
        self.calls: list[str] = []

    def query_dos_device(self, device: str):
        self.calls.append(device)
        return self.devices.get(device.upper())

    def drive_type(self, root: str) -> int:
        self.calls.append(root)
        return self.types.get(root.upper(), ps.DRIVE_UNKNOWN)


@pytest.fixture
def fake_win():
    fake = FakeWin(
        devices={
            "C:": r"\Device\HarddiskVolume3",
            "D:": r"\Device\HarddiskVolume5",
            "E:": r"\Device\HarddiskVolume9",
            "Z:": r"\Device\LanmanRedirector\;Z:0000000000012345\server\share",
            "Y:": r"\Device\WebDavRedirector\;Y:0\x",
            "S:": r"\??\C:\Work\subst",
            "N:": r"\??\Z:\x",
            "R:": r"\Device\CdRom0",
        },
        types={
            "C:\\": ps.DRIVE_FIXED,
            "D:\\": ps.DRIVE_FIXED,
            "E:\\": ps.DRIVE_REMOVABLE,
            "R:\\": ps.DRIVE_CDROM,
        },
    )
    ps.set_win_for_tests(fake)
    yield fake
    ps.set_win_for_tests(None)


NO_SYNC: list[str] = []


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        (r"C:\Work\ws.rmdb", PathClass.LOCAL),
        (r"c:/Work/סביבה.rmdb", PathClass.LOCAL),
        (r"\\?\C:\Work\ws.rmdb", PathClass.LOCAL),
        (r"E:\usb\ws.rmdb", PathClass.REMOVABLE),
        (r"Z:\share\ws.rmdb", PathClass.NETWORK),
        (r"Y:\dav\ws.rmdb", PathClass.NETWORK),
        (r"\\server\share\ws.rmdb", PathClass.NETWORK),
        (r"\\192.0.2.1\share\ws.rmdb", PathClass.NETWORK),
        (r"\\?\UNC\server\share\ws.rmdb", PathClass.NETWORK),
        (r"\\.\PhysicalDrive0", PathClass.DEVICE),
        (r"\\?\Volume{1234}\x", PathClass.DEVICE),
        (r"S:\x\ws.rmdb", PathClass.LOCAL),  # subst of a local folder
        (r"N:\x\ws.rmdb", PathClass.NETWORK),  # subst of a network drive
        (r"R:\ws.rmdb", PathClass.OPTICAL),
        (r"Q:\missing\ws.rmdb", PathClass.MISSING_DRIVE),
        (r"ws.rmdb", PathClass.RELATIVE),
        (r"C:ws.rmdb", PathClass.RELATIVE),
        (r"\Work\ws.rmdb", PathClass.RELATIVE),
        ("", PathClass.INVALID),
        ("C:\\a\x00b", PathClass.INVALID),
    ],
)
def test_classification_table(fake_win, path, expected):
    assert ps.classify_path(path, sync_roots=NO_SYNC).path_class is expected


def test_sync_roots_and_name_heuristic(fake_win):
    roots = [r"C:\Users\someone\OneDrive - Contoso"]
    assert ps.classify_path(r"C:\Users\someone\OneDrive - Contoso\Docs\ws.rmdb", sync_roots=roots).path_class is PathClass.SYNC
    assert ps.classify_path(r"c:\users\SOMEONE\onedrive - contoso\ws.rmdb", sync_roots=roots).path_class is PathClass.SYNC
    assert ps.classify_path(r"D:\Work\OneDrive\ws.rmdb", sync_roots=NO_SYNC).path_class is PathClass.SYNC
    assert ps.classify_path(r"D:\Work\Dropbox\ws.rmdb", sync_roots=NO_SYNC).path_class is PathClass.SYNC
    assert ps.classify_path(r"D:\Work\OneDriveless\ws.rmdb", sync_roots=NO_SYNC).path_class is PathClass.LOCAL
    assert ps.classify_path(r"C:\Users\someone\OneDrive - Contoso2\ws.rmdb", sync_roots=roots).path_class is PathClass.SYNC


def test_sync_roots_read_from_environment(fake_win, monkeypatch):
    monkeypatch.setenv("OneDrive", r"D:\Cloud\Drive")
    monkeypatch.setattr(ps, "_read_registry_onedrive", lambda: [])
    monkeypatch.setattr(ps, "_read_dropbox_roots", lambda: [r"D:\Boxes\Dbx"])
    assert ps.classify_path(r"D:\Cloud\Drive\a\ws.rmdb").path_class is PathClass.SYNC
    assert ps.classify_path(r"D:\Boxes\Dbx\ws.rmdb").path_class is PathClass.SYNC
    assert ps.classify_path(r"D:\Elsewhere\ws.rmdb").path_class is PathClass.LOCAL


def test_lexical_classification_does_no_windows_calls(fake_win):
    for p in (r"\\server\share\x.rmdb", r"ws.rmdb", r"\\.\PhysicalDrive0", r"D:\Work\OneDrive\x"):
        ps.classify_path(p, sync_roots=NO_SYNC)
    assert fake_win.calls == []


def test_drive_letter_classification_only_asks_about_the_drive_not_the_path(fake_win):
    ps.classify_path(r"C:\very\secret\project\ws.rmdb", sync_roots=NO_SYNC)
    assert fake_win.calls and all(len(c) <= 3 for c in fake_win.calls), fake_win.calls


def test_error_codes_for_unusable_classes(fake_win):
    assert ps.classify_path(r"\\s\x\a.rmdb", sync_roots=NO_SYNC).error_code == "unsafe_network"
    assert ps.classify_path(r"D:\OneDrive\a.rmdb", sync_roots=NO_SYNC).error_code == "unsafe_sync"
    assert ps.classify_path(r"C:\a.rmdb", sync_roots=NO_SYNC).error_code is None
    assert ps.classify_path(r"E:\a.rmdb", sync_roots=NO_SYNC).ok  # removable is allowed (with a warning)


@pytest.mark.parametrize(
    "name",
    ["CON", "con", "PRN.txt", "aux.tar.gz", "NUL", "COM1", "com9.rmdb", "LPT3", "CONIN$", "con .txt"],
)
def test_reserved_names(name):
    assert ps.name_problem(name) == "reserved"


@pytest.mark.parametrize(
    ("name", "problem"),
    [
        ("", "empty"),
        ("   ", "empty"),
        (".", "dot"),
        ("..", "dot"),
        ("a<b", "invalid_char"),
        ("a:b", "invalid_char"),
        ('a"b', "invalid_char"),
        ("a|b", "invalid_char"),
        ("a?b", "invalid_char"),
        ("a*b", "invalid_char"),
        ("a\x01b", "invalid_char"),
        ("trailing.", "trailing_dot_or_space"),
        ("trailing ", "trailing_dot_or_space"),
        ("x" * 256, "too_long"),
    ],
)
def test_invalid_names(name, problem):
    assert ps.name_problem(name) == problem


@pytest.mark.parametrize("name", ["מחלקת מחקר", "01_תכנון", "a b.c", "COM10", "console", "נתונים_גולמיים", "x" * 255, "ü.txt"])
def test_valid_names(name):
    assert ps.name_problem(name) is None


def test_safe_file_stem_keeps_hebrew_and_fixes_hazards():
    assert ps.safe_file_stem("מחלקת מחקר") == "מחלקת מחקר"
    assert ps.safe_file_stem('a<b>:"c"') == "a_b___c_"
    assert ps.safe_file_stem("CON") == "_CON"
    assert ps.safe_file_stem("   ") == "workspace"
    assert ps.safe_file_stem("name...") == "name"
    assert ps.name_problem(ps.safe_file_stem("x" * 400)) is None


def test_length_problem():
    assert ps.length_problem("C:\\" + "a" * 100) is None
    assert ps.length_problem("C:\\" + "a" * 300) == 303
