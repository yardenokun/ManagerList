# ResearchManager — project specification (working document)

The authoritative requirements are in [docs/MASTER_PROMPT.md](docs/MASTER_PROMPT.md). This document records the
decisions taken while implementing them, the deliberate deviations, and the defaults chosen for open questions, so a
reviewer can tell what the code is meant to do. Status lives in [IMPLEMENTATION_STATUS.md](IMPLEMENTATION_STATUS.md).

## 1. Product
Local-first, fully offline, **Hebrew-only RTL** Windows 10+ desktop application for research/engineering project and
task management. One workspace = one SQLite file. Modular monolith: `core/` (Qt-free rules), `services/`
(filesystem, locking, backup, path safety), `database/` (connection, migrations), `ui/` (PySide6). Hebrew display name:
**מערכת ניהול מחקר ופרויקטים**; executable `ResearchManager.exe`; workspace `*.rmdb`; backup `*.rmbak`.
Not a multi-user server: one writer at a time per workspace file, on a local drive.

## 2. Technology (pinned; see `pyproject.toml`, `uv.lock`, `requirements.lock.txt` with hashes)
| Area | Decision | Note |
|---|---|---|
| Runtime | Python 3.12.13 (uv), PyInstaller 6.x one-folder, windowed, no UPX | one-folder keeps the LGPL Qt DLLs replaceable |
| GUI | PySide6-Essentials 6.8.3 (Widgets/Gui/Svg) | **no Addons**: Qt Charts/Graphs are GPLv3, so charts will be QPainter |
| Database | stdlib `sqlite3`, explicit ordered list of Python migration modules | deviation: spec names SQLAlchemy/Alembic; the explicit runner is simpler to freeze and audit |
| Settings | YAML via PyYAML `safe_load`/`safe_dump`, atomic write, corrupt file quarantined | `%LOCALAPPDATA%\ResearchManager\settings.yaml` |
| Excel (Phase 4) | openpyxl 3.1.5 + defusedxml | |
| Fonts / icons | Segoe UI primary; Noto Sans (Hebrew) bundled (OFL); Tabler icons (MIT) | licenses in `packaging/licenses` |
| Tests | pytest + pytest-qt (offscreen), ruff | |

## 3. Workspace format and safety (implemented, Phase 1)
- SQLite file with `application_id = 0x524D4442` ("RMDB"), `user_version` = schema version, `meta` table (format,
  uid, name, created_at, origin, archived_at), `schema_migration` ledger, append-only `audit_log` (triggers block
  UPDATE/DELETE). STRICT tables, `foreign_keys=ON`, `secure_delete=ON`, `synchronous=FULL`, `trusted_schema=OFF`,
  `journal_mode=DELETE` (a WAL file would be created even by a read-only open of a hot database).
- **Open** = classify path lexically (no I/O) → read 100-byte header → open `mode=ro` → verify format/uid, schema
  fingerprint, quick check → verdict (OK / NEEDS_MIGRATION / NEWER_RO_ONLY / HOT_JOURNAL / errors). Only after that
  a read-write open with a byte-range lock `<db>-lock`. Opening never uses `rwc`.
- **Create** builds `<name>.rmdb.creating-<id>`, migrates, seeds, integrity-checks, then `os.rename` (never
  overwrites). **Migration** requires a verified pre-migration backup first; one transaction; FK + integrity checks.
- **Backup/restore/duplicate/import** use the SQLite online backup API into `*.partial-<id>`, verified, then renamed;
  the destination must not exist. Duplicate and import get a new workspace uid where the spec requires it; an
  imported copy is marked `origin=imported_snapshot` and shows a banner. Restore previews the backup read-only.
- **Read-only**: no migration, backup, audit, lock file or reminder writes; the UI disables mutating actions and the
  service layer refuses them.
- **Locations**: UNC, mapped/network drives, optical drives, device paths and sync folders (OneDrive, Dropbox) are
  refused for live databases (`services/pathsafety.py`: lexical first, then `QueryDosDeviceW`/`GetDriveTypeW` on the
  drive letter only). The refusal explains why and offers to import a local copy.
- **Recents** are `{name, path, last_opened, workspace_uid}` strings; the launcher never touches them. Removing or
  clearing history rewrites only the settings file.

## 4. Hebrew / RTL rules
`Application.setLayoutDirection(RightToLeft)`, `QLocale(he_IL)`, Qt's `qtbase_he.qm` (bundled) plus a gap
translator for strings Qt's file lacks; sidebar on the right; dates `dd/MM/yyyy`, 24-hour time. Paths, ids and drive
letters are shown through LTR isolates (display only) or LTR widgets. Latin appears only for allowlisted acronyms and
product/file names. Technical (English) error details are confined to logs and the details pane.

## 5. Threading
One read-write connection, used only on the GUI thread. `WorkerHub` pools: `io`(2), `work`(2), `db_bg`(1); jobs carry a
cancel token and a session epoch (results from a closed workspace are dropped); an exclusive key prevents overlap; a
single long-lived signal object delivers results to the GUI thread; GC runs on the GUI thread only.

## 6. Defaults chosen for open questions (reversible)
- Read-only mode disables backup/export of the database.
- The actor label is a per-user setting (default: Windows username); it is attribution, not authentication.
- Long paths are validated at ≤ 259 characters unless long-path support is verified.
- Kanban, undo and native Excel PivotTables come after the MVP; the קריטריוני דמ״ח rubric is not invented (Phase 7).
- Default workspace folder: `%USERPROFILE%\ResearchManager` (Desktop/Documents may be OneDrive-redirected).

## 7. Roadmap (spec phases)
1. **Launcher and workspace foundation** — done (see status).
2. Core work model, user-defined work types with typed fields, workflow engine (versions, stages, gates), people,
   classification, progress and deadline engines, projects/tasks/steps UI.
3. Storage roots, resources, folder templates, journaled file operations.
4. Filters/saved views, dashboard, QPainter charts, pivots, Excel/CSV import-export, demo workspace, docs. (= MVP)
5–10. Calendar/scheduling, follow-ups, reviews, email/Office integration, etc. — the schema is designed not to
   block them (additive migrations; stable keys; append-only histories).
