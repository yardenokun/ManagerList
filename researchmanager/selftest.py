"""``ResearchManager.exe --self-test [--self-test-out FILE]``: end-to-end smoke test of a built bundle.

Runs entirely in a fresh temporary folder (nothing outside it is touched), needs no network, and writes a
plain-text report because the windowed executable has no console. Exit code 0 = every step passed.
"""

from __future__ import annotations

import shutil
import sqlite3
import sys
import tempfile
import traceback
from pathlib import Path

from researchmanager import __version__, app_paths


def _steps(tmp: Path, report: list[str]) -> bool:
    ok = True

    def step(name: str, fn) -> None:
        nonlocal ok
        try:
            detail = fn()
            report.append(f"PASS  {name}" + (f"  [{detail}]" if detail else ""))
        except Exception as exc:  # noqa: BLE001
            ok = False
            report.append(f"FAIL  {name}  [{type(exc).__name__}: {exc}]")
            report.append(traceback.format_exc())

    from researchmanager.core import workspace as ws
    from researchmanager.errors import ReadOnlyWorkspace
    from researchmanager.i18n import t
    from researchmanager.services import backup as bk

    step("sqlite features", lambda: _check_sqlite())
    step("bundled resources", lambda: _check_resources())
    step("hebrew catalog", lambda: t("app.title"))
    step("qt rtl + hebrew rendering", lambda: _check_qt())
    step("offline (no network modules loaded)", lambda: _check_offline())

    workspace = tmp / "סביבת בדיקה.rmdb"
    state: dict = {}

    def create():
        info = ws.create_workspace(workspace, "סביבת בדיקה", actor="selftest")
        state["uid"] = info.uid
        return f"schema {info.schema_version}"

    def open_rw():
        s = ws.open_workspace(workspace, read_only=False, actor="selftest")
        try:
            ws.record_backup(s, "selftest")
        finally:
            s.close()

    def backup():
        r = bk.copy_workspace(workspace, tmp / "גיבוי.rmbak", kind=bk.CopyKind.BACKUP, actor="selftest")
        return f"{r.size} bytes"

    def restore():
        r = bk.copy_workspace(tmp / "גיבוי.rmbak", tmp / "שוחזר.rmdb", kind=bk.CopyKind.RESTORE, actor="selftest")
        assert r.uid == state["uid"]
        s = ws.open_workspace(r.path, read_only=False, actor="selftest")
        s.close()

    def duplicate():
        r = bk.copy_workspace(workspace, tmp / "עותק.rmdb", kind=bk.CopyKind.DUPLICATE, new_name="עותק", actor="selftest")
        assert r.uid != state["uid"]

    def read_only():
        s = ws.open_workspace(workspace, read_only=True, actor="selftest")
        try:
            assert s.read_only
            try:
                s.require_writable()
            except ReadOnlyWorkspace:
                pass
            else:
                raise AssertionError("read-only session accepted a write")
            try:
                s.conn.execute("INSERT INTO meta(key, value) VALUES('x', 'y')")
            except sqlite3.OperationalError:
                pass
            else:
                raise AssertionError("read-only connection accepted a write")
        finally:
            s.close()

    def refuses_overwrite():
        from researchmanager.errors import WorkspaceError

        try:
            ws.create_workspace(workspace, "x", actor="selftest")
        except WorkspaceError as exc:
            assert exc.code == "exists"
        else:
            raise AssertionError("create overwrote an existing workspace")

    step("create workspace", create)
    step("open read-write + audit", open_rw)
    step("backup (online backup API)", backup)
    step("restore (never overwrites)", restore)
    step("duplicate (new id)", duplicate)
    step("read-only open", read_only)
    step("create refuses existing file", refuses_overwrite)
    return ok


def _check_sqlite() -> str:
    conn = sqlite3.connect(":memory:")
    try:
        conn.execute("CREATE TABLE t(a INTEGER) STRICT")
        conn.execute("SELECT json_valid('{}')").fetchone()
    finally:
        conn.close()
    assert sqlite3.sqlite_version_info >= (3, 40, 0), f"SQLite {sqlite3.sqlite_version} is too old"
    return f"sqlite {sqlite3.sqlite_version}"


def _check_resources() -> str:
    icons = list(app_paths.icons_dir().glob("*.svg"))
    fonts = list(app_paths.fonts_dir().glob("*.ttf"))
    assert icons, f"no icons in {app_paths.icons_dir()}"
    assert fonts, f"no fonts in {app_paths.fonts_dir()}"
    for required in ("app.ico", "qt_translations/qtbase_he.qm"):
        assert (app_paths.resources_dir() / required).is_file(), f"missing resource {required}"
    return f"{len(icons)} icons, {len(fonts)} fonts, app icon, Qt Hebrew translation"


def _check_offline() -> str:
    """The product has no network code: the network stack must not even be loaded."""
    loaded = [m for m in ("PySide6.QtNetwork", "ssl", "_ssl", "urllib.request", "http.client", "tkinter") if m in sys.modules]
    assert not loaded, f"network/GUI-toolkit modules loaded: {loaded}"
    return "no network modules loaded"


def _check_qt() -> str:
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QFontMetrics
    from PySide6.QtWidgets import QApplication, QDialogButtonBox, QLabel

    from researchmanager.ui.app import configure_application

    app = QApplication.instance() or QApplication(sys.argv[:1])
    configure_application(app)
    assert app.layoutDirection() == Qt.LayoutDirection.RightToLeft
    label = QLabel("שלום עולם")
    label.resize(200, 40)
    image = label.grab().toImage()
    assert not image.isNull() and image.width() > 0
    assert QFontMetrics(label.font()).horizontalAdvance("שלום") > 0
    box = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok)
    buttons = [b.text() for b in box.buttons()]
    assert buttons and all(any("֐" <= c <= "׿" for c in b) for b in buttons), buttons
    return "RTL, Hebrew Qt translation loaded"


def run_selftest(argv: list[str]) -> int:
    out_path = None
    if "--self-test-out" in argv:
        index = argv.index("--self-test-out")
        if index + 1 < len(argv):
            out_path = Path(argv[index + 1])
    report = [f"ResearchManager {__version__} self-test", f"python {sys.version.split()[0]}  frozen={app_paths.is_frozen()}"]
    tmp = Path(tempfile.mkdtemp(prefix="rm-selftest-"))
    try:
        ok = _steps(tmp, report)
    except Exception:  # noqa: BLE001
        ok = False
        report.append(traceback.format_exc())
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    report.append("RESULT: " + ("OK" if ok else "FAILED"))
    text = "\n".join(report) + "\n"
    target = out_path or Path(tempfile.gettempdir()) / "researchmanager-selftest.txt"
    try:
        target.write_text(text, encoding="utf-8")
    except OSError:
        pass
    if sys.stdout is not None:
        try:
            sys.stdout.write(text)
        except (UnicodeEncodeError, OSError):
            pass
    return 0 if ok else 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(run_selftest(sys.argv))
