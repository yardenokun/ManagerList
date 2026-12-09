"""Default configuration for a new workspace (Hebrew classification, status labels, example type, lifecycle template).

Configuration only - never fake records. ``apply_defaults`` is idempotent (guarded by the
``seed.version`` workspace setting) so it can run both at creation and after a migration.
"""

from __future__ import annotations

import sqlite3

SEED_VERSION = 1


def apply_defaults(conn: sqlite3.Connection) -> None:
    """Insert the default configuration once. Must be called inside the caller's transaction."""
    # Filled in by the Phase 2 seed work; kept as a no-op until the tables it targets exist.
    return None
