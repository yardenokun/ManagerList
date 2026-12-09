"""m0001: workspace core (meta, migration ledger, settings, append-only audit log)."""

VERSION = 1
NAME = "core"

SQL = """
CREATE TABLE meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
) STRICT, WITHOUT ROWID;

CREATE TABLE schema_migration (
    version     INTEGER PRIMARY KEY,
    name        TEXT NOT NULL,
    checksum    TEXT NOT NULL,
    applied_at  TEXT NOT NULL,
    app_version TEXT NOT NULL
) STRICT;

CREATE TABLE workspace_setting (
    key        TEXT PRIMARY KEY,
    value_json TEXT NOT NULL CHECK (json_valid(value_json))
) STRICT, WITHOUT ROWID;

CREATE TABLE audit_log (
    id             INTEGER PRIMARY KEY,
    occurred_at    TEXT NOT NULL,
    actor_label    TEXT NOT NULL,
    actor_person_id INTEGER,
    entity_kind    TEXT NOT NULL,
    entity_id      INTEGER,
    operation      TEXT NOT NULL,
    changes_json   TEXT CHECK (changes_json IS NULL OR json_valid(changes_json)),
    reason         TEXT,
    batch_uid      TEXT
) STRICT;

CREATE INDEX ix_audit_entity ON audit_log (entity_kind, entity_id, occurred_at);
CREATE INDEX ix_audit_time ON audit_log (occurred_at);

CREATE TRIGGER audit_log_no_update BEFORE UPDATE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit_append_only'); END;

CREATE TRIGGER audit_log_no_delete BEFORE DELETE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit_append_only'); END;
"""
