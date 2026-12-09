# Phase 2 contract (for everyone writing code in this phase)

Read this first, then `CLAUDE.md` (invariants and pitfalls) and the spec sections you were pointed to in
`docs/MASTER_PROMPT.md`. Phase 2 = work model + user-defined work types and workflows (spec sections 7-11).

## 1. What exists
* Phase 1: launcher, workspace create/open/backup (`core/workspace.py`, `services/*`), WorkerHub, dialogs, theme.
* Schema `m0002_work` (people, classification, work types + typed fields, projects, tasks, steps, dependencies,
  histories, deadline policy) and `m0003_workflow` (definitions, immutable versions, pinned instances, history).
  **Read the SQL**: `researchmanager/database/migrations/m0002_work.py`, `m0003_workflow.py`. The DB enforces many
  invariants with CHECKs/triggers (cycle guards, immutable published versions, append-only histories, typed field
  values, single leader/owner). Do not weaken them. If you believe a migration has a bug, STOP and report it in your
  result instead of editing it (the foundation owner will fix it).
* `core/constants.py` (states, roles, field types...), `core/store.py` (audited insert/update/archive helpers),
  `core/seed.py` (`apply_defaults(conn)`, filled by the seed task), `core/audit.py`, `errors.py`.
* Test fixtures (`tests/conftest.py`): `session` (writable, seeded), `bare_session` (writable, NOT seeded - use for
  exact-count tests), `ro_session` (read-only), `make_workspace`, `rtl_app`, `controller`, `qtbot`.
  Until the seed task lands, `session` and `bare_session` are identical; write tests that do not assume empty
  classification tables (use unique names, look rows up by id).

## 2. Service conventions (`researchmanager/core/<module>.py`, Qt-free)
* Mutations take `session: WorkspaceSession` first. Pure reads may take `conn` (`session.conn`) so they work in
  read-only sessions. The session connection is GUI-thread only (`RM_ASSERT_THREAD=1` in tests).
* Write through `store.insert / update / set_archived`, or a compound operation inside `with tx(session.conn):` that
  records audit rows via `session.record(kind, id, operation, changes, reason)`. `session.require_writable()` first.
  Nested `tx` becomes a savepoint, so services can call each other. A failed compound operation must leave no partial
  state (assert this in tests by forcing a failure midway).
* Validate in the service, never rely on a raw `sqlite3.IntegrityError` leaking to the UI. Raise
  `ValidationError("code", **params)` where `error.<code>` exists in a Hebrew catalog part. Shared codes already
  present: `required, too_long, bad_date, entity_not_found, duplicate_name, in_use, has_history, invalid_value,
  cycle, archived_ref`. Add area-specific codes to your own catalog part. Catch DB integrity errors you can predict
  (unique names, cycles from triggers) and convert them to these codes.
* Names/titles: store `name_norm` via `store.add_norm` / `store.norm`. Uniqueness is among non-archived rows.
* Dates are ISO `YYYY-MM-DD` strings (`store.check_date`); timestamps are UTC ISO (`store.now()`).
* Archive instead of delete wherever history matters; hard delete only where the spec allows ("delete metadata with
  confirmation") and only when nothing references the row. Restoring an archived task/project keeps its state.
* Audit: entity kinds are the singular table name (`person`, `category`, `project`, `task`, `step`, `work_type`,
  `field_definition`, `workflow_definition`, `workflow_version`, `workflow_instance`, ...). Operation names are short
  snake_case verbs. Add a Hebrew `audit.op.<operation>` key for every new operation you introduce.
* Return types: ids for creates, `sqlite3.Row` (access by column name) or small frozen dataclasses for reads.
  Keep functions small and documented; no hidden global state.
* Everything user-facing is Hebrew; English appears only in code, logs, `ValidationError.detail`.

## 3. Hebrew catalog rules
* Each task owns catalog part module(s) named in its brief (`researchmanager/i18n/he_<area>.py`, a `PART` dict).
  Never edit `he.py` or another task's part. A duplicate key anywhere is an import-time error.
* Keys: `<area>.<thing>`; error messages `error.<code>`; audit `audit.op.<operation>`. Values: Hebrew only; Latin only
  from the allowlist in `tests/test_i18n_catalog.py`; placeholders `{lower_snake}`; avoid number-agreement grammar
  ("משימות: {n}"). Every `t("literal")` key must exist; tests enforce it.
* Glossary (use consistently): משימה (task), פרויקט (project), תת-פרויקט (subproject), שלב (workflow stage),
  צעד (checklist step), שער (gate), תוצר (deliverable), אישור (approval), מעבר (transition), סוג (work type),
  שדה מותאם (custom field), קטגוריה, נושא (subject), תגית (tag), עדיפות, מצב ביצוע (execution state), תהליך
  (workflow), תבנית (template), גרסה, טיוטה, פורסם, בארכיון, אחראי/בעלים (owner), מוביל (leader), משתתף, בודק
  (reviewer), משקיף (observer). Execution states: טרם התחיל, בביצוע, בהמתנה, חסום, מוקפא, הושלם, בוטל.
  Dates dd/MM/yyyy (`i18n.fmt_date`); never hard-code formats.

## 4. Tests
* pytest, files named in your brief; fast (< 30 s per file); parametrize boundaries exhaustively; assert both the
  happy path and every refusal path (read-only session, archived references, duplicates, cycles, bad dates).
* Prove invariants at the DB level too where the DB owns them (try the illegal SQL directly and expect IntegrityError).
* Do not touch `tests/conftest.py`; put helpers in `tests/helpers_<area>.py` (plain module, imported by name).
* Run only your own test files plus `tests/test_i18n_catalog.py tests/test_static_bans.py`. If a global test fails
  because of another task's in-progress files, say so in your result; do not "fix" their files.
* Lint only your files: `uv run ruff check <your files>` (set `UV_SYSTEM_CERTS=1`). Line length 110.

## 5. UI conventions (`researchmanager/ui/...`)
* Pages: `ui/pages/<name>.py`, class names fixed by `ui/main_window.PAGES` (already wired as placeholders:
  `PeoplePage, ClassificationPage, WorkTypesPage, ProjectsPage, TasksPage`; constructor
  `(controller, session, parent=None)`). Dialogs/editors: `ui/editors/<name>.py` (create the package), widgets shared
  by your area under `ui/widgets/<area>_*.py`. **Register every new QWidget subclass in your area's
  `tests/screens_<area>.py`** (factories build the widget with realistic Hebrew data) or `EXEMPT` for text-less
  building blocks; `tests/test_ui_l10n.py` fails on unregistered classes and checks Hebrew-only text, RTL and clipping.
* Style references: `ui/launcher.py`, `ui/pages/overview.py`, `ui/theme.py` (objectName styling: heading, subheading,
  muted, primary, banner), `ui/icons.py` (Tabler icons by name; only icons in `resources/icons` exist - copy more from
  the Tabler set only if licensed MIT and add them to the bundle), `ui/dialogs.py` (info/warn/confirm/choose/
  show_error: use these, never raw QMessageBox/QFileDialog).
* RTL rules: `StartLabel` for values next to Hebrew labels, `LtrLabel`/`LtrLineEdit` for ids/paths/emails,
  `ltr()` for inline Latin tokens, `ui/widgets/tables.py::select_row` instead of `selectRow` (Qt RTL bug), dates via
  `fmt_date`. No string literals in Qt text setters (everything through `t()`), including tooltips, placeholders,
  accessible names, table headers, combo items, context menus and dialog button labels.
* Read-only sessions (`session.read_only`): disable/hide every mutating control; the service layer also refuses.
* Destructive actions need `dialogs.confirm`. Errors: catch `RMError` and call `dialogs.show_error`.
* Work runs on the GUI thread (SQLite is local and fast); use `run_with_busy` only for genuinely long operations.
* Layouts must not clip text at 1366x768 and at the page minimum (960x600 window), 100/125/150% scale
  (`tests/test_ui_dpi.py`); verify by rendering and LOOKING at screenshots (`widget.grab().save(...)`, then read the
  PNG): sidebar/primary content on the right, labels right-aligned, tables with headers at the right, no overlaps.

## 6. Boundaries
* Edit only the files your brief lists (plus new files with your prefix). No git, no pip/uv add, no network, no
  edits to `docs/MASTER_PROMPT.md`, migrations, `conftest.py`, `he.py`, `main_window.py`, `screens.py`.
* No placeholder/fake behavior presented as real, no invented data. Mark anything you could not complete explicitly
  in your result.
* Definition of done: tests green, ruff clean on your files, catalog complete, result report states files created,
  public API (signatures), decisions/deviations, and anything the next task must know.
