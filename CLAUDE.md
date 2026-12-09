# ResearchManager — working conventions

Local-first, offline, **Hebrew-only RTL** Windows desktop app: PySide6 + embedded SQLite, shipped as a PyInstaller
folder. The full requirements are in `docs/MASTER_PROMPT.md`; decisions and defaults are in
`PROJECT_SPECIFICATION.md`; what is verified vs. pending is in `IMPLEMENTATION_STATUS.md`. Keep those two in step
with the code — never claim something works without a test or a recorded manual check.

## Commands (always through uv; one-time dev downloads only)
- `set UV_SYSTEM_CERTS=1` — pip/uv TLS fails on this machine without it.
- `uv run pytest -q` — full suite (offscreen Qt). `uv run ruff check .` must stay clean.
- `run.bat` — run from source. `build.bat [fast]` — tests, PyInstaller build, bundle audit, EXE `--self-test`.
- `uv run python main.py --self-test --self-test-out report.txt` — the same self-test the EXE runs.

## Invariants (each one has a test; do not weaken them)
1. Every launch starts at the neutral workspace selector. **Recents are inert strings** shown as "לא נבדק": never
   stat/resolve/open/enumerate/thumbnail/validate them at startup (`tests/test_recents_inert.py`, AST ban in
   `tests/test_static_bans.py`). No QFileInfo/QDir/QCompleter/QFileSystemModel/QFileIconProvider/QFileSystemWatcher
   in launcher/settings code. File dialogs always get an explicit, safe start directory (`ui/dialogs.py`).
2. **Opening never creates or replaces a database.** Create builds `*.creating-<id>` then `os.rename` (fails if the
   target exists). Copies go to `*.partial-<id>` and are renamed after verification.
3. **Read-only means zero writes**: no migration, backup, audit row, lock file or reminder. `mode=ro` + `query_only`,
   `session.require_writable()` in services, disabled actions in the UI.
4. No network, telemetry or auto-update code. The EXE audit forbids Qt6Network/ssl; `--self-test` asserts no
   network module is imported. Tests run with an audit hook that fails on any socket use.
5. All app-owned text is Hebrew via `t("key")` (`i18n/he.py`); a missing key raises in tests (`RM_STRICT_I18N=1`).
   No English fallback, no string literals in Qt text setters. Technical details live only in log files and the
   "technical details" pane of error dialogs.
6. Paths, ids and drive letters are Latin: show them through `ltr()` (display only — never store/copy/export the
   isolate characters) or `LtrLabel`/`LtrLineEdit`. `RMError.user_message()` isolates `drive/path/uid` params.
7. Live databases only on local fixed drives: UNC, mapped/network and sync folders (OneDrive/Dropbox) are refused
   before any I/O (`services/pathsafety.py`), with an offer to import a local copy.
8. No AI features. No claims of compatibility/tests that were not actually run.

## Pitfalls we hit (read before touching the UI or workers)
- **Qt threads:** Qt objects must be created *and destroyed* on the GUI thread. `WorkerHub` owns exactly one
  long-lived `_Signals` object (job ids travel in the payload). A per-job QObject was destroyed on a pool thread by
  the auto-deleted `QRunnable` and crashed the process (access violation inside `sqlite3.connect` on another
  thread). Python's automatic cyclic GC can also finalize Qt objects in whichever thread allocates, so
  `configure_application` disables it and collects from a GUI-thread timer (`install_gui_thread_gc`).
  Regression tests: `tests/test_workers.py` (thread-affinity section).
- **`QTranslator.translate` must return `None`** (not `""`) for "not found" — `""` blanks every Qt string
  (`i18n/qt_gaps.py`, `tests/test_qt_gap_translations.py`).
- **Never call `QTableView.selectRow`** in this RTL app (invalid column at viewport width → blank selection). Use
  `ui/widgets/tables.py::select_row`.
- Digit-only/Latin-only labels flip to the left edge in RTL: use `StartLabel` for values next to Hebrew labels.
- `fmt_datetime` returns an LTR-isolated run so "dd/MM/yyyy HH:mm" reads identically everywhere.
- SQLite: `journal_mode=DELETE` (not WAL) so read-only opens leave no `-wal/-shm`; STRICT tables; Python 3.12
  `autocommit=True` with explicit `BEGIN IMMEDIATE` via `database.connection.tx()`.
- The session connection is used on the GUI thread only (`RM_ASSERT_THREAD=1` in tests); workers get plain data or
  open their own short-lived read-only connection.
- PySide6-Essentials only. Qt Charts/Graphs are GPLv3: charts are drawn with QPainter.
- Desktop/Documents are OneDrive-redirected on the dev machine: the default workspace folder is
  `%USERPROFILE%\ResearchManager`.

## Tests and proof techniques
- `tests/screens.py` is the registry of every screen; `test_ui_l10n.py` fails if a new `QWidget` subclass in
  `researchmanager/ui` is neither registered nor exempt. Add new pages/dialogs there.
- `tests/uicheck.py`: Latin-text detector (allowlist of acronyms; `ltr()`-isolated values are exempt), RTL direction
  check, clipping check. `tests/test_ui_dpi.py` renders every screen at 100/125/150 % and dark mode in subprocesses
  and saves screenshots to `tests/artifacts/screens/` (gitignored) — look at them.
- `tests/test_flows.py` drives the real controller/launcher/main window with scripted modal answers.
- Use synthetic temporary workspaces only. Fixture folder names contain Hebrew, spaces and `# % & ; = +`.

## Style
- Python 3.12, ruff (line length 110), type hints, explicit `encoding=` on every text open, parameterized SQL only
  (f-strings in SQL are banned by a test), YAML via `safe_load`/`safe_dump`.
- Commit at each verified phase checkpoint; end commit messages with the attribution line the session requires.
