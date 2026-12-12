"""Packaged-application self test: `Manager-ist.exe --self-test [--self-test-out FILE]`.

Runs the parts that break in a frozen build (SQLite, Qt plugins, icons, Excel, backup, the main window, the Win32
calls of the probe) in a temporary folder and prints one OK/FAIL line per check. Exit code 0 only when every check
passed. It needs a desktop session (the real Qt platform plugin is part of what is checked); nothing is written
outside the temporary folder, and the user's recent-workspaces list is never touched.
"""

import contextlib
import shutil
import sqlite3
import sys
import tempfile
import traceback
from datetime import date
from pathlib import Path

from manager_ist import logic

_REQUIRED_SQLITE = (3, 37, 0)  # STRICT tables


def _build_workspace(parent: str):
    """A small workspace made only through the repository (Hebrew text included)."""
    from manager_ist.workspace import create_workspace

    ws = create_workspace(parent, "בדיקה עצמית")
    repo = ws.repo
    person = repo.add_person("דנה בדיקה")
    project = repo.add_item("project", "פרויקט בדיקה")
    done = next(s["id"] for s in repo.list_items("status") if s["kind"] == "done")
    today = date.today().isoformat()
    steps = [{"title": "שלב ראשון", "done": True}, {"title": "שלב שני", "done": False}]
    repo.save_task({"title": "משימה פתוחה", "responsible_id": person, "project_id": project,
                    "current_due": "2000-01-01"}, [], steps)  # fmt: skip
    repo.save_task({"title": "משימה שהושלמה", "responsible_id": person, "status_id": done,
                    "completed_date": today}, [], [])  # fmt: skip
    return ws


def _check_sqlite(_ctx) -> str:
    if sqlite3.sqlite_version_info < _REQUIRED_SQLITE:
        raise RuntimeError(f"SQLite {sqlite3.sqlite_version} is too old")
    return f"SQLite {sqlite3.sqlite_version}"


def _check_logic(ctx) -> str:
    ws = ctx["ws"]
    rows = ws.repo.all_tasks(date.today())
    summary = logic.summarize(rows)
    assert (summary.total, summary.done, summary.overdue) == (2, 1, 1), summary
    open_task = next(r for r in rows if r.title == "משימה פתוחה")
    assert open_task.progress == 50 and open_task.deadline == logic.DEADLINE_OVERDUE, open_task
    stored = logic.hash_password("סיסמה")  # PBKDF2 needs OpenSSL's libcrypto, which the exe carries for it
    assert logic.check_password("סיסמה", stored), "the password hash does not round-trip"
    return "2 tasks, summary and progress as expected, password hash round trip"


def _check_qt_and_icons(ctx) -> str:
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QIcon, QImageReader
    from PySide6.QtWidgets import QApplication

    from manager_ist.ui.app import configure_application, icon, resource_path

    app = QApplication.instance() or QApplication(sys.argv[:1])
    configure_application(app)
    ctx["app"] = app
    assert app.layoutDirection() == Qt.LayoutDirection.RightToLeft
    formats = {bytes(f).decode() for f in QImageReader.supportedImageFormats()}
    assert {"svg", "ico", "png"} <= formats, formats  # the image-format plugins were bundled
    assert not icon("plus").isNull() and not icon("plus").pixmap(24, 24).isNull(), "SVG icons do not render"
    assert not QIcon(str(resource_path("app.ico"))).pixmap(128, 128).isNull(), "app.ico does not load"
    assert resource_path("qt_translations/qtbase_he.qm").is_file(), "Hebrew Qt translation missing"
    return f"platform '{app.platformName()}', formats {sorted(formats & {'svg', 'ico', 'png'})}"


def _check_excel(ctx) -> str:
    from manager_ist import excel
    from manager_ist.workspace import create_workspace

    ws = ctx["ws"]
    rows = ws.repo.all_tasks(date.today())
    excel.refresh_workbook(ws, excel.export_rows(ws.repo, rows))
    assert ws.workbook_path.is_file(), "workbook was not written"
    headers, body = excel.read_workbook(ws.workbook_path)["משימות"]
    other = create_workspace(ctx["tmp"], "יעד הייבוא")
    try:
        results = excel.validate_rows(other.repo, excel.auto_map(headers), body)
        summary = excel.commit_import(other.repo, results)
        assert summary.created_tasks == 2, summary
        titles = sorted(t.title for t in other.repo.all_tasks(date.today()))
        assert titles == ["משימה פתוחה", "משימה שהושלמה"], titles
    finally:
        other.close()
    return "workbook written, read back and imported into a second workspace"


def _check_backup_and_reopen(ctx) -> str:
    from manager_ist.workspace import backup_now, check_workspace, open_workspace

    ws = ctx["ws"]
    backup = backup_now(ws)
    assert backup.is_file() and backup.stat().st_size > 0
    check_workspace(str(ws.folder))
    ws.conn.close()
    again = open_workspace(str(ws.folder))
    try:
        assert len(again.repo.all_tasks(date.today())) == 2
    finally:
        again.conn.close()
    ctx["ws"] = open_workspace(str(ws.folder))  # the next checks use a fresh connection
    return "backup made, workspace checked and reopened"


def _check_main_window(ctx) -> str:
    from PySide6.QtCore import Qt

    from manager_ist.ui.app import apply_theme
    from manager_ist.ui.context import AppContext
    from manager_ist.ui.main_window import MainWindow

    app = ctx["app"]
    window = MainWindow(AppContext(ctx["ws"]))
    ctx["ws"] = None  # the window owns (and closes) the workspace now
    window.setWindowOpacity(0)  # a real window is needed for painting, but nobody should see a flash
    window.show()
    app.processEvents()
    try:
        assert window.layoutDirection() == Qt.LayoutDirection.RightToLeft
        brightness = {}
        for theme in ("light", "dark"):  # apply_theme, not the window's button: that would save the choice
            apply_theme(app, theme)
            window.build()
            app.processEvents()
            image = window.grab().toImage()
            points = [(x, y) for x in range(0, image.width(), 37) for y in range(0, image.height(), 29)]
            assert len({image.pixel(x, y) for x, y in points}) > 8, f"the {theme} main window painted (almost) nothing"
            brightness[theme] = sum(image.pixelColor(x, y).lightness() for x, y in points) / len(points)
            for index in range(3):  # every page can be shown (the settings page is built the first time)
                window.show_page(index)
                app.processEvents()
                assert not window.stack.currentWidget().grab().isNull()
        assert brightness["dark"] < brightness["light"] - 80, f"the dark theme is not dark: {brightness}"
    finally:
        apply_theme(app, "light")
        window.close()
        app.processEvents()
    return "main window painted in both themes, every page shown, closed"


def _check_probe(ctx) -> str:
    """The Win32 calls of the shared-folder probe (ctypes, the error codes) work in the frozen program: suite 1 on a
    temporary folder, which leaves nothing behind. An ordinary folder is not hardened, so that one verdict is a
    failure by design; what matters here is that the calls ran and the write path works."""
    from manager_ist import probe

    folder = Path(ctx["tmp"]) / "probe-target"
    folder.mkdir()
    report = probe.run(str(folder))
    for line in ("עבר - יצירה, כתיבה, flush וסגירה", "עבר - קריאה חוזרת באותם בתים", "הקשחת התיקייה"):
        assert line in report, f"the probe report lacks '{line}':\n{report}"
    assert not any(folder.iterdir()), "the probe left files behind"
    return "suite 1 created, flushed and read back a file, and cleaned up"


def _check_every_module_imports(_ctx) -> str:
    """Every module of our package imports in the exe, also the ones that only a menu or a worker loads: a module
    that the build excluded from something it imports fails here and not at the user. (A module that the build left
    out altogether is not listed by the walk: build_check.py finds it.)"""
    import importlib
    import pkgutil

    names: dict[str, None] = {}  # manager_ist.ui has no __init__.py: only the exe lists it from the package above
    for package in ("manager_ist", "manager_ist.ui"):
        path = importlib.import_module(package).__path__
        names.update(dict.fromkeys(m.name for m in pkgutil.walk_packages(path, package + ".")))
    assert "manager_ist.ui.main_window" in names, f"the walk found {list(names)}"
    for name in names:
        importlib.import_module(name)
    return f"{len(names)} modules of manager_ist imported"


def _check_no_network_code(_ctx) -> str:
    names = ("PySide6.QtNetwork", "ssl", "socket", "_socket", "select", "selectors", "http.client", "urllib.request",
             "subprocess", "multiprocessing")
    leaked = sorted(m for m in sys.modules if m in names)
    assert not leaked, f"network modules were loaded: {leaked}"
    return "no network modules loaded"


CHECKS = (
    ("sqlite", _check_sqlite),
    ("logic", _check_logic),
    ("qt-and-icons", _check_qt_and_icons),
    ("excel", _check_excel),
    ("backup-and-reopen", _check_backup_and_reopen),
    ("main-window", _check_main_window),
    ("probe", _check_probe),
    ("every-module-imports", _check_every_module_imports),  # before the last check: it sees what these loaded
    ("no-network", _check_no_network_code),
)


def run(out_path: str | None) -> int:
    """Run every check, report to stdout (when there is one) and `out_path`; returns the process exit code."""
    lines: list[str] = []
    ctx: dict = {"tmp": tempfile.mkdtemp(prefix="rm-selftest-")}
    try:
        ctx["ws"] = _build_workspace(ctx["tmp"])
        ok = True
        for name, check in CHECKS:
            try:
                lines.append(f"OK    {name}: {check(ctx)}")
            except Exception as error:  # report every failure, then continue with the next check
                ok = False
                lines.append(f"FAIL  {name}: {error!r}")
                lines.extend("      " + line for line in traceback.format_exc().rstrip().splitlines())
    except Exception as error:
        ok = False
        lines.append(f"FAIL  setup: {error!r}")
        lines.extend("      " + line for line in traceback.format_exc().rstrip().splitlines())
    finally:
        if ctx.get("ws") is not None:
            with contextlib.suppress(sqlite3.Error):
                ctx["ws"].conn.close()
        shutil.rmtree(ctx["tmp"], ignore_errors=True)
    lines.append("SELF-TEST " + ("PASSED" if ok else "FAILED"))
    text = "\n".join(lines) + "\n"
    if sys.stdout is not None:  # a windowed executable has no console
        sys.stdout.write(text)
    if out_path:
        Path(out_path).write_text(text, encoding="utf-8")
    return 0 if ok else 1
