"""Windows file calls for the shared-folder probe (ctypes), kept apart because Python's own file functions lose the
Win32 error code that tells "no permission" from "server down" from "missing".

Worker threads only: any call here can block for a minute on a slow or dead file server, and nothing here touches
Qt objects or the sqlite connection. The server is reached only through ordinary Windows file calls; there are no
sockets of our own. Every failure is an OSError whose `.winerror` is the Win32 code; `classify` turns a code into
one of the kinds below (never classify by the Python exception class: error 53 or 67 arrives as FileNotFoundError,
exactly like a missing file).
"""

from __future__ import annotations

import ctypes
import os
import threading
import time
from ctypes import wintypes as wt
from typing import NamedTuple

# ------------------------------------------------------------------------------------------------ error kinds

DENIED, CREDENTIALS, MISSING, UNAVAILABLE, IN_USE = "denied", "credentials", "missing", "unavailable", "in_use"
FULL = "full"  # no free space, or a quota used up
TIMEOUT, UNKNOWN = "timeout", "unknown"  # our own time limit expired / a code that is in no list
TIMED_OUT, NO_CODE = -2, -1  # the codes `attempt` returns for those two (no Win32 code exists for them)

_CODES = {
    DENIED: {5, 65},
    CREDENTIALS: {86, 1219, 1244, 1272, 1326, 1327, 1328, 1329, 1330, 1331, 1385, 1793, 1907, 1909},
    MISSING: {2, 3, 67, 123, 161, 206, 267},  # 67: the server answered but the share is gone
    UNAVAILABLE: {21, 51, 53, 54, 55, 58, 59, 64, 69, 70, 71, 88, 121, 1117, 1130, 1167, 1201, 1203, 1222, 1225, 1226,
                  1229, 1231, 1232, 1233, 1234, 1236, 1238, 1256, 1311, 1355, 1722, 1908},  # fmt: skip
    IN_USE: {32, 33, 170},
    FULL: {39, 112, 1295, 1816},
}
FILE_EXISTS = {80, 183}  # a name that is already taken: the answer of a create that must not overwrite


def classify(code: int) -> str:
    """The kind of a failure from its Win32 code (`TIMED_OUT` for our own time limit; anything unlisted is UNKNOWN).
    The Hebrew sentence of each kind is in probe.py."""
    if code == TIMED_OUT:
        return TIMEOUT
    return next((kind for kind, codes in _CODES.items() if code in codes), UNKNOWN)


# ------------------------------------------------------------------------------------------------ the Win32 calls

_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_adv = ctypes.WinDLL("advapi32", use_last_error=True)
_mpr = ctypes.WinDLL("mpr", use_last_error=True)
_net = ctypes.WinDLL("netapi32", use_last_error=True)
_shell = ctypes.WinDLL("shell32", use_last_error=True)


def _fn(library, name: str, restype, *argtypes):
    function = getattr(library, name)
    function.restype, function.argtypes = restype, argtypes
    return function


_CreateFile = _fn(_k32, "CreateFileW", wt.HANDLE, wt.LPCWSTR, wt.DWORD, wt.DWORD, wt.LPVOID, wt.DWORD, wt.DWORD, wt.HANDLE)
_WriteFile = _fn(_k32, "WriteFile", wt.BOOL, wt.HANDLE, wt.LPCVOID, wt.DWORD, wt.LPDWORD, wt.LPVOID)
_ReadFile = _fn(_k32, "ReadFile", wt.BOOL, wt.HANDLE, wt.LPVOID, wt.DWORD, wt.LPDWORD, wt.LPVOID)
_FlushFileBuffers = _fn(_k32, "FlushFileBuffers", wt.BOOL, wt.HANDLE)
_CloseHandle = _fn(_k32, "CloseHandle", wt.BOOL, wt.HANDLE)
_OpenThread = _fn(_k32, "OpenThread", wt.HANDLE, wt.DWORD, wt.BOOL, wt.DWORD)
_CancelSynchronousIo = _fn(_k32, "CancelSynchronousIo", wt.BOOL, wt.HANDLE)
_GetCurrentProcess = _fn(_k32, "GetCurrentProcess", wt.HANDLE)
_GetDriveType = _fn(_k32, "GetDriveTypeW", wt.UINT, wt.LPCWSTR)
_LocalFree = _fn(_k32, "LocalFree", wt.LPVOID, wt.LPVOID)
_OpenProcessToken = _fn(_adv, "OpenProcessToken", wt.BOOL, wt.HANDLE, wt.DWORD, ctypes.POINTER(wt.HANDLE))
_GetTokenInformation = _fn(_adv, "GetTokenInformation", wt.BOOL, wt.HANDLE, wt.DWORD, wt.LPVOID, wt.DWORD, wt.LPDWORD)
_SidToString = _fn(_adv, "ConvertSidToStringSidW", wt.BOOL, wt.LPVOID, ctypes.POINTER(wt.LPWSTR))
_LookupAccountSid = _fn(_adv, "LookupAccountSidW", wt.BOOL, wt.LPCWSTR, wt.LPVOID, wt.LPWSTR, wt.LPDWORD, wt.LPWSTR,
                        wt.LPDWORD, wt.LPDWORD)  # fmt: skip
_GetNamedSecurityInfo = _fn(_adv, "GetNamedSecurityInfoW", wt.DWORD, wt.LPCWSTR, wt.DWORD, wt.DWORD,
                            ctypes.POINTER(wt.LPVOID), wt.LPVOID, wt.LPVOID, wt.LPVOID, ctypes.POINTER(wt.LPVOID))  # fmt: skip
_UniversalName = _fn(_mpr, "WNetGetUniversalNameW", wt.DWORD, wt.LPCWSTR, wt.DWORD, wt.LPVOID, wt.LPDWORD)
_NetShareGetInfo = _fn(_net, "NetShareGetInfo", wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD, ctypes.POINTER(wt.LPVOID))
_NetApiBufferFree = _fn(_net, "NetApiBufferFree", wt.DWORD, wt.LPVOID)
_IsUserAnAdmin = _fn(_shell, "IsUserAnAdmin", wt.BOOL)

# access rights, creation dispositions and flags (winnt.h / fileapi.h)
FILE_ADD_FILE, FILE_ADD_SUBDIRECTORY = 0x2, 0x4  # the rights on a FOLDER
FILE_WRITE_DATA, FILE_APPEND_DATA = 0x2, 0x4  # the same bits on a FILE
DELETE, WRITE_DAC, WRITE_OWNER = 0x10000, 0x40000, 0x80000
GENERIC_READ, GENERIC_WRITE = 0x80000000, 0x40000000
SHARE_ALL = 7  # read | write | delete: never keep anybody else out of a file we only look at
CREATE_NEW, OPEN_EXISTING = 1, 3
WRITE_THROUGH, NO_BUFFERING, BACKUP_SEMANTICS = 0x80000000, 0x20000000, 0x02000000  # BACKUP_SEMANTICS opens a folder
_INVALID_HANDLE = ctypes.c_void_p(-1).value
_SECTOR = 4096  # NO_BUFFERING needs reads in whole sectors into an aligned buffer


def _error() -> OSError:
    return ctypes.WinError(ctypes.get_last_error())


class FileHandle:
    """An open file or folder (CreateFileW). Every failure is an OSError carrying the Win32 code; use `with`."""

    def __init__(self, path: str, access: int, *, disposition: int = OPEN_EXISTING, flags: int = 0, share: int = SHARE_ALL):
        handle = _CreateFile(path, access, share, None, disposition, flags, None)
        if handle in (None, _INVALID_HANDLE):
            raise _error()
        self.handle = handle

    def write(self, data: bytes) -> None:
        written = wt.DWORD()
        if not _WriteFile(self.handle, data, len(data), ctypes.byref(written), None) or written.value != len(data):
            raise _error()

    def flush(self) -> None:
        if not _FlushFileBuffers(self.handle):
            raise _error()

    def read(self, size: int = 65536) -> bytes:
        """Up to `size` bytes (a multiple of 4096) from the start; works on a handle opened with NO_BUFFERING too."""
        buffer = ctypes.create_string_buffer(size + _SECTOR)
        start = (ctypes.addressof(buffer) + _SECTOR - 1) // _SECTOR * _SECTOR
        got = wt.DWORD()
        if not _ReadFile(self.handle, ctypes.c_void_p(start), size, ctypes.byref(got), None):
            raise _error()
        return ctypes.string_at(start, got.value)

    def close(self) -> None:
        _CloseHandle(self.handle)

    def __enter__(self) -> FileHandle:
        return self

    def __exit__(self, *_exc) -> None:
        self.close()


def can_open(path: str, access: int, *, folder: bool = False) -> None:
    """Opens `path` with `access` and closes it again, writing nothing. With a folder and FILE_ADD_FILE (or
    FILE_ADD_SUBDIRECTORY) this is the dry run of "may I create a file here": it matched the real create in every
    layout tried. It raises the OSError (with the Win32 code) when Windows says no."""
    FileHandle(path, access, flags=BACKUP_SEMANTICS if folder else 0).close()


# ------------------------------------------------------------------------------------------------ time limits


class Outcome(NamedTuple):
    code: int  # 0 = it worked, else the Win32 code (NO_CODE: an OSError without one, TIMED_OUT: our time limit)
    value: object  # what fn returned (None after a failure)
    seconds: float


def _cancel_io(thread_id: int) -> None:
    handle = _OpenThread(0x1, False, thread_id)  # THREAD_TERMINATE is the right CancelSynchronousIo asks for
    if handle:
        _CancelSynchronousIo(handle)
        _CloseHandle(handle)


def attempt(fn, timeout: float = 30.0) -> Outcome:
    """Runs fn() in a helper thread, waits up to `timeout` seconds and never raises an OSError: the Outcome carries
    the Win32 code instead (any other exception of fn is raised again). When the time is up Windows is asked to
    cancel the call the helper is stuck in (tested on a blocked local read; a hung server connection is untested);
    a helper that still does not return is abandoned (daemon thread)."""
    box: dict = {}
    started = threading.Event()

    def target() -> None:
        box["thread"] = threading.get_native_id()
        started.set()
        try:
            box["value"] = fn()
        except Exception as error:  # an OSError becomes a code below; a mistake in our own code is raised again
            box["error"] = error

    start = time.perf_counter()
    helper = threading.Thread(target=target, daemon=True)
    helper.start()
    started.wait()
    helper.join(timeout)
    if helper.is_alive():
        _cancel_io(box["thread"])
        helper.join(1)  # the cancelled call usually returns at once; its late result is ignored
        return Outcome(TIMED_OUT, None, time.perf_counter() - start)
    seconds = time.perf_counter() - start
    error = box.get("error")
    if error is None:
        return Outcome(0, box.get("value"), seconds)
    if not isinstance(error, OSError):
        raise error
    return Outcome(getattr(error, "winerror", None) or NO_CODE, None, seconds)


# ------------------------------------------------------------------------------------------------ who and where


def _sid_text(sid) -> str:
    text = wt.LPWSTR()
    if not _SidToString(sid, ctypes.byref(text)):
        raise _error()
    try:
        return text.value
    finally:
        _LocalFree(text)


def user_sid() -> str:
    """The SID of the account the program runs as (from its token)."""
    token = wt.HANDLE()
    if not _OpenProcessToken(_GetCurrentProcess(), 0x8, ctypes.byref(token)):  # TOKEN_QUERY
        raise _error()
    try:
        size = wt.DWORD()
        _GetTokenInformation(token, 1, None, 0, ctypes.byref(size))  # TokenUser: first ask how big the answer is
        buffer = ctypes.create_string_buffer(size.value)
        if not _GetTokenInformation(token, 1, buffer, size, ctypes.byref(size)):
            raise _error()
        return _sid_text(ctypes.c_void_p.from_buffer(buffer).value)  # TOKEN_USER starts with the pointer to the SID
    finally:
        _CloseHandle(token)


def is_elevated_admin() -> bool:
    """True for an administrator running elevated: such a token passes almost every permission check, so a probe
    run that way says little about what an ordinary editor may do. An account that has Full control in the folder's
    ACL (a member of the board-admins group, say) is NOT detected here, elevated or not: nothing on the client can tell."""
    return bool(_IsUserAnAdmin())


def owner_of(path: str) -> str:
    """Owner of a file or folder as 'DOMAIN\\name (S-1-5-...)', or just '(S-1-5-...)' when the name cannot be
    resolved. Proves who CREATED a file, nothing about who is at the keyboard."""
    owner, descriptor = wt.LPVOID(), wt.LPVOID()
    code = _GetNamedSecurityInfo(path, 1, 1, ctypes.byref(owner), None, None, None, ctypes.byref(descriptor))
    if code:
        raise ctypes.WinError(code)
    try:
        name, domain = ctypes.create_unicode_buffer(256), ctypes.create_unicode_buffer(256)
        size_name, size_domain, kind = wt.DWORD(256), wt.DWORD(256), wt.DWORD()
        known = _LookupAccountSid(None, owner, name, ctypes.byref(size_name), domain, ctypes.byref(size_domain),
                                  ctypes.byref(kind))  # fmt: skip
        who = f"{domain.value}\\{name.value} " if known else ""
        return f"{who}({_sid_text(owner)})"
    finally:
        _LocalFree(descriptor)


def _on_this_pc(unc_path: str) -> bool:
    """True for a share served by this very PC (\\\\localhost, \\\\127.x.x.x, \\\\::1 or its own name)."""
    server = unc_path.lstrip("\\").split("\\")[0].lower()
    this_pc = os.environ.get("COMPUTERNAME", "?").lower()
    return server in ("localhost", "::1") or server.startswith("127.") or server.split(".")[0] == this_pc


def canonical_path(path: str) -> tuple[str, str]:
    """('unc' | 'mapped' | 'local', the path in the form every PC can use). A mapped network drive becomes its
    \\\\server\\share\\... form (drive letters differ between PCs); a local path stays as it is, and so does a share
    of this very PC ('local': it measures no server)."""
    path = os.path.normpath(path)
    if path.startswith("\\\\?\\"):  # extended-length form: drop the prefix so the checks below see an ordinary path
        path = "\\\\" + path[8:] if path[4:8].upper() == "UNC\\" else path[4:]
    if path.startswith("\\\\"):
        return ("local" if _on_this_pc(path) else "unc"), path
    if path[1:2] != ":" or _GetDriveType(path[:3]) != 4:  # 4 = DRIVE_REMOTE
        return "local", path
    buffer, size = ctypes.create_string_buffer(2048), wt.DWORD(2048)
    code = _UniversalName(path, 1, buffer, ctypes.byref(size))  # level 1: UNIVERSAL_NAME_INFO
    if code:
        raise ctypes.WinError(code)
    unc = ctypes.cast(buffer, ctypes.POINTER(ctypes.c_wchar_p))[0]
    return ("local" if _on_this_pc(unc) else "mapped"), unc


def share_flags(unc_path: str) -> int:
    """SHARE_INFO_1005 flags of the share that holds a \\\\server\\share\\... path: caching (Offline Files) mode in
    bits 0x30, 0x1 / 0x2 DFS link / root, 0x800 access-based enumeration. Asks the server through Windows."""
    server, share = unc_path.lstrip("\\").split("\\")[:2]
    buffer = wt.LPVOID()
    code = _NetShareGetInfo(f"\\\\{server}", share, 1005, ctypes.byref(buffer))
    if code:
        raise ctypes.WinError(code)
    try:
        return ctypes.cast(buffer, ctypes.POINTER(wt.DWORD))[0]
    finally:
        _NetApiBufferFree(buffer)
