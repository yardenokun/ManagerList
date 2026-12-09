"""Shared environment for screen factories (kept separate so per-area registries can import it)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from researchmanager.core import workspace as ws


@dataclass
class ScreenEnv:
    controller: object
    workspace: Path
    sessions: list


def open_session(env: ScreenEnv, read_only: bool = False):
    session = ws.open_workspace(env.workspace, read_only=read_only, actor="דנה כהן")
    env.sessions.append(session)
    return session
