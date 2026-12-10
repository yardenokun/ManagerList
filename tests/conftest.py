"""Shared fixtures. Every test runs offscreen, without network access and without touching the user's real data."""

import os
import sys
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"
# `researchmanager` and `tools` are importable without installing the project
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402

from researchmanager.workspace import create_workspace  # noqa: E402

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
