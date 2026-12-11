"""The Win32 file layer of the shared-folder probe: error classification, handles, time limits, identity."""

import ctypes
import os
import re
import time
from ctypes import wintypes as wt

import pytest

from manager_ist import winfile


def raises_code(fn) -> int:
    with pytest.raises(OSError) as caught:
        fn()
    return caught.value.winerror


# ------------------------------------------------------------------------------------------------ classification


@pytest.mark.parametrize(
    ("code", "kind"),
    [
        (5, winfile.DENIED), (65, winfile.DENIED),
        (86, winfile.CREDENTIALS), (1219, winfile.CREDENTIALS), (1326, winfile.CREDENTIALS),
        (1330, winfile.CREDENTIALS), (1331, winfile.CREDENTIALS), (1385, winfile.CREDENTIALS), (1909, winfile.CREDENTIALS),
        (2, winfile.MISSING), (3, winfile.MISSING), (67, winfile.MISSING), (123, winfile.MISSING), (161, winfile.MISSING),
        (53, winfile.UNAVAILABLE), (59, winfile.UNAVAILABLE), (64, winfile.UNAVAILABLE), (121, winfile.UNAVAILABLE),
        (1231, winfile.UNAVAILABLE), (1232, winfile.UNAVAILABLE), (58, winfile.UNAVAILABLE), (1722, winfile.UNAVAILABLE),
        (51, winfile.UNAVAILABLE), (1203, winfile.UNAVAILABLE), (1222, winfile.UNAVAILABLE), (1225, winfile.UNAVAILABLE),
        (1272, winfile.CREDENTIALS), (1907, winfile.CREDENTIALS),
        (32, winfile.IN_USE), (33, winfile.IN_USE), (170, winfile.IN_USE),
        (39, winfile.FULL), (112, winfile.FULL), (1295, winfile.FULL), (1816, winfile.FULL),
        (winfile.TIMED_OUT, winfile.TIMEOUT),
        (87, winfile.UNKNOWN), (winfile.NO_CODE, winfile.UNKNOWN), (0, winfile.UNKNOWN),
    ],
)  # fmt: skip
def test_the_win32_code_decides_the_kind(code, kind):
    assert winfile.classify(code) == kind


def test_no_code_is_in_two_kinds():
    seen: dict[int, str] = {}
    for kind, codes in winfile._CODES.items():
        for code in codes:
            assert code not in seen, f"{code} is in {seen[code]} and {kind}"
            seen[code] = kind


def test_a_missing_path_is_a_missing_kind_even_though_python_says_file_not_found(tmp_path):
    code = raises_code(lambda: winfile.FileHandle(str(tmp_path / "nope.txt"), winfile.GENERIC_READ))
    assert winfile.classify(code) == winfile.MISSING and code in (2, 3)


# ------------------------------------------------------------------------------------------------ handles


def test_create_write_flush_read_back_with_and_without_the_cache(tmp_path):
    path = str(tmp_path / "a.csv")
    data = bytes(range(256)) * 2
    with winfile.FileHandle(path, winfile.GENERIC_WRITE, disposition=winfile.CREATE_NEW, flags=winfile.WRITE_THROUGH, share=1) as h:
        h.write(data)
        h.flush()
    for flags in (0, winfile.NO_BUFFERING):
        with winfile.FileHandle(path, winfile.GENERIC_READ, flags=flags) as h:
            assert h.read() == data


def test_a_create_that_must_not_overwrite_says_the_name_is_taken(tmp_path):
    path = str(tmp_path / "a.csv")
    winfile.FileHandle(path, winfile.GENERIC_WRITE, disposition=winfile.CREATE_NEW).close()
    code = raises_code(lambda: winfile.FileHandle(path, winfile.GENERIC_WRITE, disposition=winfile.CREATE_NEW))
    assert code in winfile.FILE_EXISTS


def test_the_dry_run_on_a_folder_writes_nothing(tmp_path):
    winfile.can_open(str(tmp_path), winfile.FILE_ADD_FILE, folder=True)
    winfile.can_open(str(tmp_path), winfile.FILE_ADD_SUBDIRECTORY, folder=True)
    assert list(tmp_path.iterdir()) == []
    code = raises_code(lambda: winfile.can_open(str(tmp_path / "nope"), winfile.FILE_ADD_FILE, folder=True))
    assert winfile.classify(code) == winfile.MISSING


def test_a_handle_that_was_not_opened_for_writing_cannot_write(tmp_path):
    path = tmp_path / "a.csv"
    path.write_bytes(b"x")
    with winfile.FileHandle(str(path), winfile.GENERIC_READ) as h:
        assert winfile.classify(raises_code(lambda: h.write(b"y"))) == winfile.DENIED


# ------------------------------------------------------------------------------------------------ time limits


def test_attempt_returns_the_value_the_code_and_the_time(tmp_path):
    ok = winfile.attempt(lambda: 42)
    assert (ok.code, ok.value) == (0, 42) and ok.seconds >= 0
    missing = winfile.attempt(lambda: winfile.can_open(str(tmp_path / "nope"), winfile.GENERIC_READ))
    assert missing.code in (2, 3) and missing.value is None
    plain = winfile.attempt(lambda: open(tmp_path / "nope").close())
    assert plain.code in (2, winfile.NO_CODE)


def test_attempt_gives_up_when_the_time_is_over_and_does_not_wait_for_the_call():
    start = time.perf_counter()
    outcome = winfile.attempt(lambda: time.sleep(3), timeout=0.2)
    assert outcome.code == winfile.TIMED_OUT and winfile.classify(outcome.code) == winfile.TIMEOUT
    assert time.perf_counter() - start < 2.5


def test_attempt_cancels_a_call_that_is_stuck_in_a_file_read():
    reader, writer = os.pipe()  # a read on an empty pipe blocks in ReadFile until the writer sends or closes
    try:
        outcome = winfile.attempt(lambda: os.read(reader, 1), timeout=0.5)
    finally:
        os.close(writer)
        os.close(reader)
    assert outcome.code == winfile.TIMED_OUT
    assert outcome.seconds < 1.0  # the helper ended at once after the cancel (without it: the timeout plus the 1 s join)


def test_a_mistake_in_the_called_code_is_not_hidden_as_a_win32_code():
    with pytest.raises(ZeroDivisionError):
        winfile.attempt(lambda: 1 / 0)


# ------------------------------------------------------------------------------------------------ who and where


def test_the_user_sid_and_the_owner_of_a_new_file(tmp_path):
    sid = winfile.user_sid()
    assert re.fullmatch(r"S-1-(5-21|12-1)(-\d+)+", sid)  # a domain or local account, or an Entra ID account
    path = tmp_path / "a.csv"
    path.write_bytes(b"x")
    owner = winfile.owner_of(str(path))
    assert owner.endswith(")") and "(S-1-" in owner
    assert isinstance(winfile.is_elevated_admin(), bool)


def test_canonical_path_leaves_local_and_unc_paths_alone(tmp_path):
    assert winfile.canonical_path(str(tmp_path)) == ("local", str(tmp_path))
    assert winfile.canonical_path("\\\\server\\share\\Board") == ("unc", "\\\\server\\share\\Board")
    assert winfile.canonical_path("relative\\folder")[0] == "local"


def test_canonical_path_reads_the_extended_length_form_like_the_ordinary_one(tmp_path):
    assert winfile.canonical_path("\\\\?\\" + str(tmp_path)) == ("local", str(tmp_path))
    assert winfile.canonical_path("\\\\?\\UNC\\server\\share\\Board") == ("unc", "\\\\server\\share\\Board")
    assert winfile.canonical_path("\\\\?\\unc\\server\\share") == ("unc", "\\\\server\\share")


@pytest.mark.parametrize(
    ("path", "kept"),
    [("\\\\localhost\\x", "\\\\localhost\\x"), ("\\\\LOCALHOST\\share\\Board", "\\\\LOCALHOST\\share\\Board"),
     ("\\\\127.0.0.1\\x", "\\\\127.0.0.1\\x"), ("\\\\127.5.6.7\\x\\y", "\\\\127.5.6.7\\x\\y"), ("\\\\::1\\x", "\\\\::1\\x"),
     ("\\\\MYPC\\x", "\\\\MYPC\\x"), ("\\\\mypc\\share", "\\\\mypc\\share"), ("\\\\mypc.corp.local\\x", "\\\\mypc.corp.local\\x"),
     ("\\\\?\\UNC\\localhost\\x", "\\\\localhost\\x"), ("\\\\?\\UNC\\MYPC\\x\\y", "\\\\MYPC\\x\\y")],
)  # fmt: skip
def test_a_share_of_this_very_pc_is_local_because_it_measures_no_server(monkeypatch, path, kept):
    monkeypatch.setenv("COMPUTERNAME", "MYPC")
    assert winfile.canonical_path(path) == ("local", kept)


@pytest.mark.parametrize("path", ["\\\\SRV\\share\\x", "\\\\MYPCX\\share", "\\\\my\\share", "\\\\128.0.0.1\\x",
                                  "\\\\?\\UNC\\SRV\\share\\x", "\\\\localhost2\\x"])  # fmt: skip
def test_a_share_of_another_machine_stays_a_server_path(monkeypatch, path):
    monkeypatch.setenv("COMPUTERNAME", "MYPC")
    assert winfile.canonical_path(path)[0] == "unc"


def test_a_mapped_drive_becomes_its_server_path(monkeypatch):
    def universal_name(path, level, buffer, size):  # UNIVERSAL_NAME_INFOW: a pointer to the text that follows it
        assert path == "Z:\\Board"
        text = "\\\\srv\\share\\Board".encode("utf-16-le") + b"\0\0"
        ctypes.c_void_p.from_buffer(buffer).value = ctypes.addressof(buffer) + 8
        ctypes.memmove(ctypes.addressof(buffer) + 8, text, len(text))
        return 0

    monkeypatch.setattr(winfile, "_GetDriveType", lambda root: 4 if root == "Z:\\" else 3)  # 4 = DRIVE_REMOTE
    monkeypatch.setattr(winfile, "_UniversalName", universal_name)
    assert winfile.canonical_path("Z:\\Board") == ("mapped", "\\\\srv\\share\\Board")
    assert winfile.canonical_path("C:\\Board") == ("local", "C:\\Board")


def test_a_mapped_drive_that_leads_to_this_pc_is_local_too(monkeypatch):
    def universal_name(path, level, buffer, size):
        text = "\\\\MYPC\\c$\\Board".encode("utf-16-le") + b"\0\0"
        ctypes.c_void_p.from_buffer(buffer).value = ctypes.addressof(buffer) + 8
        ctypes.memmove(ctypes.addressof(buffer) + 8, text, len(text))
        return 0

    monkeypatch.setenv("COMPUTERNAME", "MYPC")
    monkeypatch.setattr(winfile, "_GetDriveType", lambda root: 4)
    monkeypatch.setattr(winfile, "_UniversalName", universal_name)
    assert winfile.canonical_path("Z:\\Board") == ("local", "\\\\MYPC\\c$\\Board")


def test_a_mapped_drive_that_windows_cannot_resolve_is_an_error_with_its_code(monkeypatch):
    monkeypatch.setattr(winfile, "_GetDriveType", lambda root: 4)
    monkeypatch.setattr(winfile, "_UniversalName", lambda path, level, buffer, size: 1222)  # no network
    assert raises_code(lambda: winfile.canonical_path("Z:\\Board")) == 1222


def test_share_flags_needs_a_server_and_a_share():
    with pytest.raises(ValueError):
        winfile.share_flags("\\\\server")


def test_share_flags_asks_for_info_level_1005_of_the_share_in_the_path(monkeypatch):
    asked, freed, flags = [], [], wt.DWORD(0x830)

    def share_info(server, share, level, out):
        asked.append((server, share, level))
        out._obj.value = ctypes.addressof(flags)  # byref(buffer): hand back a pointer to the SHARE_INFO_1005 flags
        return 0

    monkeypatch.setattr(winfile, "_NetShareGetInfo", share_info)
    monkeypatch.setattr(winfile, "_NetApiBufferFree", freed.append)
    assert winfile.share_flags("\\\\srv\\share\\Board\\log") == 0x830
    assert asked == [("\\\\srv", "share", 1005)] and len(freed) == 1


def test_share_flags_the_servers_refusal_is_an_error_with_its_code(monkeypatch):
    monkeypatch.setattr(winfile, "_NetShareGetInfo", lambda server, share, level, out: 5)
    assert raises_code(lambda: winfile.share_flags("\\\\srv\\share")) == 5
