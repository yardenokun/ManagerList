"""Static guarantees checked on the source tree (AST), complementing the runtime proofs."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

PKG = Path(__file__).resolve().parent.parent / "researchmanager"

# Modules that handle remembered (recent) paths: they must contain no way to probe the filesystem at all.
INERT_MODULES = ["ui/launcher.py", "settings.py"]
PROBING_ATTRS = {
    "stat", "lstat", "exists", "isdir", "isfile", "islink", "realpath", "resolve", "iterdir", "scandir", "listdir",
    "walk", "glob", "rglob", "getsize", "getmtime", "getctime", "access", "samefile", "readlink", "startfile",
}
BANNED_NAMES = {
    "QFileInfo", "QDir", "QFileSystemModel", "QFileIconProvider", "QCompleter", "QFileSystemWatcher",
    "QFileDialog", "QStorageInfo", "QDirIterator", "ctypes", "subprocess", "open",
}
# Launcher/settings may read/write ONLY their own settings file; settings.py needs a few file operations.
SETTINGS_ALLOWED_NAMES = {"open"}  # none used, kept explicit
SETTINGS_ALLOWED_ATTRS = set()

NETWORK_MODULES = {"socket", "urllib", "http", "requests", "ftplib", "smtplib", "telnetlib", "xmlrpc", "ssl", "asyncio", "imaplib", "poplib"}


def parse(rel: str) -> ast.AST:
    return ast.parse((PKG / rel).read_text(encoding="utf-8"))


@pytest.mark.parametrize("rel", INERT_MODULES)
def test_inert_modules_have_no_probing_apis(rel):
    tree = parse(rel)
    names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
    attrs = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
    imported = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            imported |= {a.name.split(".")[0] for a in n.names}
        elif isinstance(n, ast.ImportFrom) and n.module:
            imported.add(n.module.split(".")[0])
            imported |= {a.name for a in n.names}
    assert not (PROBING_ATTRS & attrs), f"{rel}: probing attributes {PROBING_ATTRS & attrs}"
    assert not (BANNED_NAMES & (names | imported)), f"{rel}: banned names {BANNED_NAMES & (names | imported)}"


def test_no_network_modules_imported_anywhere():
    offenders = []
    for path in PKG.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for n in ast.walk(tree):
            mods = []
            if isinstance(n, ast.Import):
                mods = [a.name.split(".")[0] for a in n.names]
            elif isinstance(n, ast.ImportFrom) and n.module:
                mods = [n.module.split(".")[0]]
            offenders += [(path.name, m) for m in mods if m in NETWORK_MODULES]
    assert not offenders, offenders


def test_no_qt_network_or_webengine_imports():
    """Real import statements only (the self-test legitimately names QtNetwork in its 'must not be loaded' list)."""
    banned = ("QtNetwork", "QtWebEngine", "QtCharts", "QtGraphs", "QtDataVisualization", "QtMultimedia")
    offenders = []
    for path in PKG.rglob("*.py"):
        for n in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = []
            if isinstance(n, ast.Import):
                names = [a.name for a in n.names]
            elif isinstance(n, ast.ImportFrom):
                names = [n.module or ""] + [f"{n.module}.{a.name}" for a in n.names]
            offenders += [(path.name, name) for name in names if any(b in name for b in banned)]
    assert not offenders, offenders


def test_no_dangerous_calls():
    """No builtin eval/exec, os.system/popen, yaml.load, shell=True, pickle/marshal/shelve.

    (``QDialog.exec()`` / ``QApplication.exec()`` are Qt event-loop calls and are fine.)
    """
    bad = []
    for path in PKG.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for n in ast.walk(tree):
            if isinstance(n, ast.Call):
                func = n.func
                if isinstance(func, ast.Name) and func.id in {"eval", "exec", "compile", "__import__"}:
                    bad.append((path.name, func.id, n.lineno))
                if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
                    owner, attr = func.value.id, func.attr
                    if (owner == "os" and attr in {"system", "popen", "startfile"}) or (owner == "yaml" and attr in {"load", "unsafe_load", "full_load"}):
                        bad.append((path.name, f"{owner}.{attr}", n.lineno))
                for kw in n.keywords:
                    if kw.arg == "shell" and getattr(kw.value, "value", False) is True:
                        bad.append((path.name, "shell=True", n.lineno))
            if isinstance(n, (ast.Import, ast.ImportFrom)):
                mod = getattr(n, "module", None) or ""
                names = [a.name for a in n.names]
                if {"pickle", "marshal", "shelve", "dill", "cloudpickle"} & ({mod.split(".")[0]} | {x.split(".")[0] for x in names}):
                    bad.append((path.name, "pickle/marshal/shelve", n.lineno))
    assert not bad, bad


SQL_F_ALLOWED_PREFIXES = ("PRAGMA", "SAVEPOINT", "ROLLBACK TO", "RELEASE")


def test_sql_is_parameterized_no_fstring_values():
    bad = []
    for path in PKG.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for n in ast.walk(tree):
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in {"execute", "executemany", "executescript"}:
                if n.args and isinstance(n.args[0], ast.JoinedStr):
                    head = n.args[0].values[0]
                    first = head.value if isinstance(head, ast.Constant) else ""
                    if not str(first).lstrip().upper().startswith(SQL_F_ALLOWED_PREFIXES):
                        bad.append((path.name, n.lineno, first[:30]))
    assert not bad, bad


def test_text_files_are_opened_with_explicit_encoding():
    bad = []
    for path in PKG.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for n in ast.walk(tree):
            if not isinstance(n, ast.Call):
                continue
            func = n.func
            name = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else ""
            if name in {"read_text", "write_text"} and not any(k.arg == "encoding" for k in n.keywords):
                bad.append((path.name, n.lineno, name))
            if name == "open" and isinstance(func, ast.Name):
                mode = ""
                if len(n.args) > 1 and isinstance(n.args[1], ast.Constant):
                    mode = str(n.args[1].value)
                for k in n.keywords:
                    if k.arg == "mode" and isinstance(k.value, ast.Constant):
                        mode = str(k.value.value)
                if "b" not in mode and not any(k.arg == "encoding" for k in n.keywords):
                    bad.append((path.name, n.lineno, "open"))
    assert not bad, bad


def test_no_hardcoded_english_in_qt_text_setters():
    """Every string passed to a Qt text setter must come from t(); literals are only allowed when empty or non-textual."""
    setters = {
        "setText", "setWindowTitle", "setToolTip", "setPlaceholderText", "setStatusTip", "setWhatsThis", "setAccessibleName",
        "setHorizontalHeaderLabels", "setTitle", "addItem", "setLabelText", "setInformativeText", "setDetailedText",
    }
    ctor = {"QLabel", "QPushButton", "QAction", "QCheckBox", "QGroupBox", "QRadioButton", "QToolButton", "QTableWidgetItem", "QListWidgetItem"}
    bad = []
    for path in PKG.rglob("*.py"):
        if path.name in {"he.py", "qt_gaps.py"}:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for n in ast.walk(tree):
            if not isinstance(n, ast.Call):
                continue
            func = n.func
            name = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else ""
            if name in setters or name in ctor:
                for arg in n.args[:1]:
                    if isinstance(arg, ast.Constant) and isinstance(arg.value, str) and any(c.isalpha() and c.isascii() for c in arg.value):
                        bad.append((path.name, n.lineno, arg.value[:30]))
    assert not bad, bad
