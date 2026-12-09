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

## 6a. Phase 2 engine decisions (recorded from the wave-1 implementers and reviewers; each is reversible)
**Progress (`core/progress.py`).** Pure functions; the database feeders (`core/work_progress.py`) must set
`ProjectNode.state` / `archived` for every sub-project node, otherwise container pruning does nothing. A skipped
*non-optional* stage stays in the denominator as "not done" (reported as `required_stage_skipped`): such a process can
never show 100 % stage progress. Under `equal_subprojects` the root's own direct tasks count as one extra equal part
(`units_total` shows the real number of parts). Under effort weighting, tasks without an estimate are excluded and
counted (`excluded_no_weight`), never treated as zero. Milestone completion has no table yet (`MilestoneInput` is the
engine vocabulary; the schedule phase will feed it). Project-level status-vs-progress contradictions are not reported.
**Deadlines (`core/deadlines.py`).** Thresholds are in *calendar* days only (working-day thresholds need the Phase-5
calendar and a unit column). "Delayed" = approved current due later than the baseline (a strict subset of "schedule
changed"). `completed_at` is *not* lateness evidence (it records when completion was entered, an upper bound); the
actual finish date decides, and a missing one is flagged (`actual_date_missing`). "Today" is always passed in as the
local calendar day. Policy values above 365 can exist in a damaged file; the editor must warn, not fail.
**People (`core/people.py`).** Two people are "the same" when name + e-mail + department + role match after
normalisation (shared error code `duplicate_name`). Deleting a person removes e-mail/phone/notes from their audit rows;
the append-only audit trail still holds name/department/role (changing that needs a foundation decision).
`name_norm` of classification rows and people holds `classification.name_key` (also folds typographic quotes/dashes and
invisible characters): any later search/import matching on these columns must call `name_key`, not `store.norm`.
Zero-width joiners are stripped from names (documented side effect on ZWJ emoji).
**Work types (`core/worktypes.py`).** Duplicating a type keeps field and choice *keys* (keys are scoped per type/field and
are the stable machine names that templates/Excel mappings use). Archived fields are frozen history: their values cannot
be set or cleared. Icons must come from `worktypes.icon_names()`. Ids beyond int64 and non-integer ids are refused with
Hebrew errors. Linking a work type to folder/report templates needs columns that do not exist yet (Phase 3 migration);
only the workflow link (`set_default_workflow`) exists. Resource-typed fields do not check existence until the
resource table has rows (Phase 3).
**Workflow definitions.** Published versions are immutable (triggers on every child table); names/text that look like
paths or URLs are refused in templates (`wf_path_like_text`); export refuses when the work-type name cannot be
represented. Hebrew wording of all new catalogs has had no native-speaker review (listed in IMPLEMENTATION_STATUS).

## 6b. Schema foundation decisions (migrations m0002/m0003, unreleased and edited in place; each is reversible)
**Stable ids.** Every table's `id` is positive (`CHECK (id > 0)`; audit_log, which lives in the frozen m0001, gets a
trigger) and never changes (`<table>_id_frozen`, or the rule inside the lock trigger): history and comments name their
task/project by a bare integer, the cycle/lock/typed-value triggers identify rows by id, and a three-statement id swap
under `defer_foreign_keys` would otherwise re-attribute history, re-pin a published version or retype stored values.
**Append-only and immutable rows.** Every application connection (`connect` in every mode, `memory_connection`) sets
`PRAGMA recursive_triggers=ON`, so the DELETE triggers fire for rows an `INSERT OR REPLACE` removes. The schema does not
rely on it alone: the append-only / locked tables (audit_log, progress/deadline history, workflow_version once
published, the definition children, transition_event, gate_decision, workflow_migration) also have a BEFORE INSERT guard
that refuses an id (or uid / composite key) that already exists, whatever the conflict clause; uid and composite-key
clashes read like SQLite's own "UNIQUE constraint failed" so services still report duplicates. **Mutable rows**
(field_definition, field_choice, workflow_instance, task, project) are different: a trigger cannot see the conflict
clause, so a uid/key/task guard would also refuse `INSERT OR IGNORE`, `ON CONFLICT DO NOTHING` and upsert, the
re-runnable seed/import idioms. They keep only an explicit-id guard; a REPLACE is refused where something depends on the
row (RESTRICT keys, `field_choice_no_delete`, `has_history`) on every connection with the pragmas on. **Known limit:** a
foreign tool with `recursive_triggers` OFF can REPLACE a task/project by uid (orphaning its history) or an
unreferenced field/choice; `tests/test_schema_hardening_limits.py` proves no insert-side trigger can prevent that
without also breaking idempotent SQL, and pins the behaviour.
**Definition children** (stage, transition, gate, deliverable, step template) are locked together with a published or
retired version; a gate/deliverable/step may only point at a stage of its own version (`child_version_mismatch`), a
stage can never change version, and a stage instance keeps the key of its stage definition. The cross-row checks are
NULL-safe (a missing parent stays a FOREIGN KEY error), so under `defer_foreign_keys` every parent table re-checks, once
after its own INSERT, the children that already name it (`*_late_refs` triggers, index probes of constant cost).
**Workflow migrations:** a version change of an instance needs its LATEST `workflow_migration` row to describe exactly that
move, so an older row cannot license the same move twice.
**Validation moved into the schema** (plain, deterministic SQL from `database/migrations/sqlparts.py`): blank means any
Unicode whitespace (the same set `str.strip` uses); machine keys are `[a-z][a-z0-9_]*` (choices may start with a digit);
JSON that must be an object is checked with `json_type` and every JSON column refuses a NUL tail (`json_valid` reads a
C string, Python does not); history/audit timestamps are canonical UTC, `YYYY-MM-DDTHH:MM:SS(.ffffff)Z` (no offset, no
naive time, no blank/NUL tail, real calendar moment, hour 24 refused: across seconds the text order is the time order);
workflow stage keys outside `stage_def` (`step.stage_key`, event/instance stage keys) use the stage-key alphabet;
comment authors are non-blank; efforts/durations/budgets are finite and below 1e15, `step.weight` and `task.agg_weight`
are in (0, 1e15), `step_template.weight` is positive and finite without an upper bound (the definition service and
import/export accept the whole float range). **Open decision:** the two weight bounds cannot be equal without breaking
wave-1 or foundation pins (listed in `tests/test_schema_hardening_limits.py`); the future engine must scale a stage's
template weights (they are relative) or refuse a template it cannot represent.
**Histories** need an existing task/project (`entity_missing`) and a real actor; a task or project with history cannot be
hard-deleted (`has_history`, archive it); its comments are removed with it. `work_type_id` of tasks/projects is
`ON DELETE RESTRICT`. A workflow migration row must describe a real move (current -> different, same definition,
published target). The migration runner has a `finalize` hook that runs inside the upgrade transaction (seed + audit row
commit or roll back with the schema), and the pre-migration backup name never overwrites an earlier backup.
**Deliberately not enforced by the schema:** `deadline_policy` scope existence and orphan cleanup (`core/deadlines.py`
owns them and its tests pin that orphans persist until purged); audit_log actor validation (`copy_workspace` writes audit
rows with an empty actor; the audit timestamp and JSON ARE validated by triggers, m0001 itself is frozen); the
service-level minimum key length of 2; a single-statement swap of a parent and its child (row triggers see a half-updated
table; two UPDATEs work).

## 7. Roadmap (spec phases)
1. **Launcher and workspace foundation** — done (see status).
2. Core work model, user-defined work types with typed fields, workflow engine (versions, stages, gates), people,
   classification, progress and deadline engines, projects/tasks/steps UI.
3. Storage roots, resources, folder templates, journaled file operations.
4. Filters/saved views, dashboard, QPainter charts, pivots, Excel/CSV import-export, demo workspace, docs. (= MVP)
5–10. Calendar/scheduling, follow-ups, reviews, email/Office integration, etc. — the schema is designed not to
   block them (additive migrations; stable keys; append-only histories).
