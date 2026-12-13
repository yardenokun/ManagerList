"""Shared fixtures. Every test runs offscreen, without network access and without touching the user's real data."""

import json
import os
import sqlite3
import sys
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"
# `manager_ist` and `tools` are importable without installing the project
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest

from manager_ist import db, logic
from manager_ist.workspace import create_workspace

_network_blocked = False


def _forbid_sockets(event: str, args: tuple) -> None:
    if _network_blocked and event.startswith("socket."):
        raise RuntimeError(f"network access attempted during a test ({event})")


sys.addaudithook(_forbid_sockets)  # audit hooks cannot be removed, so the hook checks a switch


@pytest.fixture(autouse=True)
def no_network():
    """The application is offline: any attempt to create or use a socket fails the test."""
    global _network_blocked
    _network_blocked = True
    yield
    _network_blocked = False


@pytest.fixture(autouse=True)
def app_data(tmp_path_factory, monkeypatch):
    """Recent workspaces are kept under %LOCALAPPDATA%: send them to a temporary folder instead."""
    folder = tmp_path_factory.mktemp("appdata")
    monkeypatch.setenv("LOCALAPPDATA", str(folder))
    return folder


@pytest.fixture
def ws(tmp_path):
    """A fresh, empty workspace (only the default configuration), closed after the test."""
    workspace = create_workspace(str(tmp_path), "סביבת בדיקה")
    yield workspace
    workspace.close()


@pytest.fixture
def demo_ws(tmp_path):
    """The fictional demo workspace of tools/make_demo_workspace.py, closed after the test."""
    from tools.make_demo_workspace import build

    workspace = build(str(tmp_path))
    yield workspace
    workspace.close()


FROZEN_SCHEMA_V1 = Path(__file__).with_name("frozen_schema_v1.sql")
OLD_URGENCY = ["overdue", "priority", "overdue_days", "days_left"]  # the rules a workspace made before the rank has


@pytest.fixture
def make_version_1():
    """A function that makes the folder of a workspace as version 1 of the program made it (no "מזין המשימה").

    It is built from the frozen schema file, never from the current code, so it stays a version-1 file for ever.
    It holds one task and one person; `legacy=True` adds what workspaces of even earlier builds still carry (the
    removed branch tables and columns, which the program ignores).
    """

    def make(parent: Path, name: str = "ישנה", legacy: bool = False) -> Path:
        folder = parent / name
        (folder / "backups").mkdir(parents=True)
        conn = sqlite3.connect(folder / "workspace.db")
        try:
            conn.executescript(FROZEN_SCHEMA_V1.read_text(encoding="utf-8"))
            if legacy:
                conn.executescript(
                    "CREATE TABLE branch (id INTEGER PRIMARY KEY, name TEXT NOT NULL);"
                    "ALTER TABLE task ADD COLUMN branch_id INTEGER REFERENCES branch(id);"
                    "ALTER TABLE person ADD COLUMN branch_id INTEGER REFERENCES branch(id);"
                    "INSERT INTO branch (id, name) VALUES (1, 'ענף ישן');"
                )
            conn.executemany(
                "INSERT INTO setting (key, value) VALUES (?, ?)",
                [("workspace_name", name), ("warn_days", "3"), ("urgent_limit", "8"),
                 ("urgency_rules", json.dumps(OLD_URGENCY))],
            )  # fmt: skip
            conn.executemany(
                "INSERT INTO status (name, sort, kind) VALUES (?, ?, ?)",
                [(label, i, kind) for i, (kind, label) in enumerate(logic.KIND_LABELS.items(), 1)],
            )
            conn.execute("INSERT INTO person (name) VALUES ('דנה ישנה')")
            conn.execute(
                "INSERT INTO task (title, status_id, issuer_id, created_at, updated_at) "
                "VALUES ('משימה מהגרסה הישנה', 1, 1, '2026-01-01T00:00:00', '2026-01-01T00:00:00')"
            )
            conn.execute(f"PRAGMA application_id = {db.APPLICATION_ID}")
            conn.execute("PRAGMA user_version = 1")
            conn.commit()
        finally:
            conn.close()
        return folder

    return make


@pytest.fixture
def version_1_folder(make_version_1, tmp_path):
    """The folder of a version-1 workspace (see make_version_1)."""
    return make_version_1(tmp_path)
