"""Shared fixtures. Tests use synthetic temporary workspaces only; no real data or paths."""

from __future__ import annotations

import os
import sys
from pathlib import Path

# Must be set before researchmanager.i18n / Qt are imported anywhere.
os.environ.setdefault("RM_STRICT_I18N", "1")
os.environ.setdefault("RM_ASSERT_THREAD", "1")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("PYTHONUTF8", "1")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pytest  # noqa: E402

from researchmanager.core import workspace as ws  # noqa: E402


@pytest.fixture
def tmp_appdata(tmp_path, monkeypatch):
    """Redirect per-user app data and the home directory into a temp folder."""
    local = tmp_path / "LocalAppData"
    home = tmp_path / "Home"
    local.mkdir()
    home.mkdir()
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    monkeypatch.setenv("USERPROFILE", str(home))
    for var in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
        monkeypatch.delenv(var, raising=False)
    return local


@pytest.fixture
def ws_dir(tmp_path) -> Path:
    """A folder with Hebrew, spaces and URI-hostile characters in its name."""
    d = tmp_path / "סביבות עבודה #1 %20 &;=+"
    d.mkdir()
    return d


@pytest.fixture
def make_workspace(ws_dir):
    """Factory creating real workspace files; returns the path."""
    counter = {"n": 0}

    def _make(name: str = "מחלקת מחקר", filename: str | None = None, seed=ws.DEFAULT_SEED) -> Path:
        counter["n"] += 1
        path = ws_dir / (filename or f"ws{counter['n']}.rmdb")
        ws.create_workspace(path, name, actor="tester", seed=seed)
        return path

    return _make


@pytest.fixture
def workspace_path(make_workspace) -> Path:
    return make_workspace()


@pytest.fixture
def session(make_workspace):
    """A writable session on a fresh workspace WITH the default seed (Hebrew categories, labels, templates...)."""
    s = ws.open_workspace(make_workspace(), read_only=False, actor="בודק")
    yield s
    s.close()


@pytest.fixture
def bare_session(make_workspace):
    """A writable session on a fresh workspace WITHOUT any seeded configuration (exact-count tests)."""
    s = ws.open_workspace(make_workspace(seed=None), read_only=False, actor="בודק")
    yield s
    s.close()


@pytest.fixture
def ro_session(make_workspace):
    """A read-only session on a seeded workspace (every service mutation must refuse it)."""
    s = ws.open_workspace(make_workspace(), read_only=True, actor="בודק")
    yield s
    s.close()


# --------------------------------------------------------------------------------------------------
# Guards: prove that code does NOT touch the filesystem/network where it must not.
# --------------------------------------------------------------------------------------------------
import ntpath  # noqa: E402
import os as _os  # noqa: E402
import sys as _sys  # noqa: E402

_AUDIT_STATE = {"installed": False, "network_active": False, "fs": None}


class FsGuard:
    """Records (and blocks) filesystem access to any path containing one of the marker strings.

    Audit hooks cannot be removed, so one process-wide hook consults ``_AUDIT_STATE``. Python-level probes
    (os.stat, os.path.exists/isdir/..., scandir, listdir, ...) are monkeypatched because CPython raises no
    audit event for stat. Qt-native probes cannot be intercepted here; they are covered by the static ban
    on Qt file classes and by the unreachable-UNC timing assertion in test_recents_inert.py.
    """

    AUDIT_EVENTS = {
        "open", "os.listdir", "os.scandir", "os.mkdir", "os.rename", "os.remove", "os.rmdir", "os.chdir",
        "glob.glob", "shutil.copyfile", "shutil.copytree", "shutil.rmtree", "shutil.move", "sqlite3.connect",
        "os.startfile", "subprocess.Popen", "os.truncate", "os.utime", "os.chmod",
    }

    def __init__(self) -> None:
        self.markers: list[str] = []
        self.touches: list[tuple[str, str]] = []

    def arm(self, *markers: str) -> None:
        self.markers = [m.lower().replace("/", "\\") for m in markers]
        self.touches.clear()

    def matches(self, value: object) -> bool:
        try:
            text = _os.fsdecode(value) if isinstance(value, (str, bytes, _os.PathLike)) else ""
        except Exception:  # noqa: BLE001
            return False
        text = text.lower().replace("/", "\\")
        return any(m in text for m in self.markers)

    def check(self, api: str, *values: object) -> None:
        for value in values:
            if self.markers and self.matches(value):
                self.touches.append((api, _os.fsdecode(value) if not isinstance(value, int) else str(value)))
                raise OSError(f"fs_guard: blocked {api}")


def _install_audit_hook() -> None:
    if _AUDIT_STATE["installed"]:
        return
    _AUDIT_STATE["installed"] = True

    def hook(event: str, args: tuple) -> None:
        guard = _AUDIT_STATE["fs"]
        if guard is not None and event in FsGuard.AUDIT_EVENTS and args:
            try:
                guard.check(event, *[a for a in args if isinstance(a, (str, bytes, _os.PathLike))])
            except OSError as exc:
                raise exc
        if _AUDIT_STATE["network_active"] and event in ("socket.connect", "socket.getaddrinfo", "socket.bind", "socket.sendto"):
            raise AssertionError(f"unexpected network access: {event} {args!r}")

    _sys.addaudithook(hook)


@pytest.fixture(autouse=True)
def no_network():
    """No test may open sockets (the application has no network code)."""
    _install_audit_hook()
    _AUDIT_STATE["network_active"] = True
    yield
    _AUDIT_STATE["network_active"] = False


@pytest.fixture
def fs_guard(monkeypatch):
    _install_audit_hook()
    guard = FsGuard()
    _AUDIT_STATE["fs"] = guard

    def wrap(owner, name, label):
        original = getattr(owner, name)

        def patched(path=None, *args, **kwargs):
            guard.check(label, path)
            return original(path, *args, **kwargs) if path is not None else original(*args, **kwargs)

        monkeypatch.setattr(owner, name, patched)

    for fn in ("stat", "lstat", "scandir", "listdir", "readlink"):
        wrap(_os, fn, f"os.{fn}")
    for fn in ("exists", "isdir", "isfile", "islink", "isjunction", "realpath", "getsize", "getmtime", "lexists"):
        if hasattr(ntpath, fn):
            wrap(ntpath, fn, f"ntpath.{fn}")
    try:
        import nt as _nt

        for fn in ("_path_exists", "_path_isdir", "_path_isfile", "_path_islink", "_getfinalpathname", "_path_isjunction"):
            if hasattr(_nt, fn):
                wrap(_nt, fn, f"nt.{fn}")
    except ImportError:  # pragma: no cover
        pass
    yield guard
    _AUDIT_STATE["fs"] = None


@pytest.fixture(scope="session")
def rtl_app(qapp):
    """The shared QApplication configured exactly like the real application (RTL, Hebrew, theme)."""
    from researchmanager.ui.app import configure_application
    from researchmanager.ui import theme

    configure_application(qapp)
    theme.apply_theme(qapp, "light")
    return qapp


@pytest.fixture
def controller(rtl_app, tmp_appdata):
    """A real AppController with default (empty) settings stored in the temp app-data folder."""
    from researchmanager import settings as st
    from researchmanager.ui.app import AppController

    ctrl = AppController(rtl_app, st.Settings())
    ctrl.apply_theme()
    yield ctrl
    if ctrl.session is not None:
        ctrl.session.close()
    ctrl.hub.shutdown(1000)
    for window in (ctrl.launcher, ctrl.main):
        if window is not None:
            window.hide()
            window.deleteLater()
