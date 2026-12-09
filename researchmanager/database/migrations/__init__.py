"""Ordered list of schema migrations.

Migrations are Python modules listed explicitly (not discovered dynamically) so that PyInstaller
can see them. Each module defines VERSION, NAME, SQL and optionally ``upgrade(conn)``.
A migration is never edited after release: add a new one instead.
"""

from researchmanager.database.migrations import m0001_core, m0002_work, m0003_workflow

MIGRATIONS = [m0001_core, m0002_work, m0003_workflow]
