# מנהל-יסט (Manager-ist)

**מנהל-יסט** (manager + list) is a small, local, offline task and project manager for general use, not only for research.
Hebrew-only, right-to-left, Windows desktop. Its data stays on this computer and it never connects to the internet.
One program file (`Manager-ist.exe`), no installation, no Python, no database software. (The Python package in the source is
`manager_ist`; the list of recent workspaces is kept in `%LOCALAPPDATA%\Manager-ist`.)

**Status: Phase 1 (clean restart) is implemented and waits for approval. Nothing beyond Phase 1 exists.**
Requirements: [docs/PHASE1_SPEC.md](docs/PHASE1_SPEC.md) (the user's words). Design and contract: [docs/DESIGN.md](docs/DESIGN.md).

## What Phase 1 contains

- **Launcher:** "יצירת מנהל משימות חדש", "פתיחת מנהל משימות קיים" and the list
  "סביבות עבודה אחרונות" (kept as plain text; never opened or checked at start-up).
- **Workspace folder:** `workspace.db` (SQLite, the source of truth), `מנהל-יסט.xlsx` (created empty with the workspace, refreshed on request),
  `workspace.json` (view settings), `backups\` (the newest 10, made when a workspace with changes is closed).
- **Three pages:** dashboard (13 filters, 6 summary cards, interactive donut with 8 groupings (a click on a slice filters the page, a back button takes the last chart click back), urgent tasks with
  configurable ordering, compact task table), tasks (sortable, searchable, filterable, configurable columns, mark done,
  archive, open the linked folder, export the filtered tasks) and settings (12 sections, the last one is the password: people, projects, task types, default steps, subjects and subtopics, statuses, priority orders, urgency rules,
  alerts and deadlines, paths and folders (with "back up now"), display).
- **Task dialog:** all listed fields, execution steps, save / save and add another / cancel. A new task starts with
  today as the date it was received (it can be changed or cleared). The folder or document sits at the top, under the
  status: choose a document (only its location is kept), choose a folder, or make a new folder named after the task.
  Saving a task with neither asks "האם יש מסמכים למשימה?" (choose a document / make a folder / no documents): not every
  task needs one. The responsible list ends with "אחר..." and the issuer has a "+" button: both ask for the name of a
  new person.
- **Settings password:** optional, per workspace (section "סיסמה"). While one is set the settings page shows only a lock
  screen until it is typed in; the choice is kept for the session. It guards the program, not the file: the database is
  not encrypted, so anyone with the workspace folder can bypass it. A lost password cannot be recovered in the program
  (delete the row `settings_lock` from the table `setting` of `workspace.db` with any SQLite tool). Adding a person from
  the task dialog does not need it.
- **Excel:** export all or filtered tasks, refresh the workspace workbook, import with preview, column mapping,
  duplicate handling and an approval step, a documented project template.
- **Colours:** a button in the sidebar (and one on the launcher) switches the whole program between the light theme and a dark grey one; the choice is remembered in `%LOCALAPPDATA%\Manager-ist\app_settings.json`. The native Windows file and folder pickers are drawn by Windows; they were not looked at in the dark theme.
- **Windows:** every window and dialog has minimize / maximize / close and can be resized freely. The close button of
  the main window ends the program; "close workspace" in the sidebar returns to the launcher.
- **No administrator rights needed:** the exe asks Windows for none (manifest `asInvoker`, checked by every build), uses no
  registry, `Program Files` or services, and writes only to the workspace folder you choose, to `%LOCALAPPDATA%\Manager-ist`
  (the recent list) and to `%TEMP%` (the one-file exe unpacks itself there when it starts).

Screenshots (fictional demo data) are in [docs/screenshots](docs/screenshots).

## Verified status (what was actually run)

All of this ran on one machine: Windows 11 Home x64, 16 GB, 11 December 2026.

| Check | Result |
|---|---|
| `uv run pytest -q` (offscreen Qt) | 1728 tests, all passed, 0 failed, 0 skipped |
| `uv run ruff check .` | clean |
| `dist\Manager-ist.exe` | one file, 37.4 MB (37,431,228 bytes), SHA-256 in `dist\SHA256SUMS.txt` |
| Bundle audit (`packaging\build_check.py`) | OK: Qt Windows plugin, SVG, SQLite, Excel library, Hebrew translation, icon set (47 icons) present; no test code, no database files, no ssl / tkinter |
| `Manager-ist.exe --self-test` | passed (7 checks: SQLite, rules, Qt and icons, Excel round trip, backup and reopen, main window painting, no network modules loaded) |
| Without administrator rights | the test session was not elevated (Medium integrity), so tests, build, exe self-test and start-up all ran without them; creating a workspace in `C:\Program Files` or `C:\Windows` gives a Hebrew message and leaves nothing behind; a read-only database opens and a save gives a Hebrew message |
| Start-up to first window (the exe, three runs) | 2.25 / 2.18 / 2.20 s (this build, measured right after it was made, in a temporary settings folder; an early build measured 1.4 s on the same PC, the cause of the difference was not investigated, nothing in these changes runs at start-up) |
| Dark theme in the exe | the exe started in the remembered dark theme (dark window and title bar); the theme button of the launcher was clicked in the real exe through UI Automation: window and title bar switched to dark and back and the choice was saved (to a temporary settings folder). The main window of the exe is painted in both themes by `--self-test`. Looked at on this PC only (Windows 11) |
| Name of the exe | Windows shows the Hebrew product name in the file properties and `Manager-ist.exe` as the original file name; the launcher window title is "מנהל-יסט"; a copy renamed to `מנהל-יסט.exe` also ran and passed its self-test (checked on the previous build; the file name does not matter to the program) |

**Not verified:** Windows 10 on a clean machine, a managed computer's own rules (software allow-lists, a blocked or read-only `%TEMP%`, SmartScreen or antivirus on an unsigned exe), native file dialogs (tests replace them), opening the exported
files in real Microsoft Excel, high-DPI scaling, a really unreachable network share, emoji rendering. The tests drive real Qt widgets without a display; a person has not yet clicked
through the finished exe. The new people prompt ("אחר..." and the "+" button), the documents question, the document and folder buttons and the settings password lock screen were tested with real widgets offscreen (the question boxes and the native pickers are replaced by test doubles, the text box itself is tested for real) but not clicked in the finished exe.

## Run, test, build (developer machine)

Everything goes through [uv](https://docs.astral.sh/uv/). On this machine TLS only works with `UV_SYSTEM_CERTS=1`.

```
run.bat                          run from source
uv run pytest -q                 the test suite (offscreen Qt)
uv run ruff check .              lint (must stay clean)
build.bat                        tests + one-file exe + bundle audit + exe self-test  ->  dist\Manager-ist.exe
build.bat fast                   the same without the unit tests
dist\Manager-ist.exe --self-test --self-test-out result.txt
uv run python tools\make_demo_workspace.py <empty folder>     a FICTIONAL demo workspace (80 tasks)
```

Runtime dependencies: PySide6-Essentials, openpyxl, defusedxml. Nothing else is bundled; no network code is included.

## Layout

```
main.py                        start-up: launcher -> main window; --self-test
manager_ist/logic.py           pure rules (deadline states, progress, summaries, filters, grouping, urgency order)
manager_ist/db.py              SQLite schema and connection
manager_ist/repo.py            all reads and writes; Hebrew UserError messages
manager_ist/workspace.py       workspace folder, backups, recents, path warnings
manager_ist/excel.py           workbook export / import (no Qt)
manager_ist/selftest.py        what the exe checks about itself
manager_ist/ui/                Qt screens (one module per screen or toolkit part)
tests/                         pytest; tests/ui needs no display
tools/make_demo_workspace.py   developer tool, not part of the program
tools/make_app_icon.py         developer tool: rebuilds resources/app.ico from packaging/app_icon_source.png
packaging/                     PyInstaller spec, bundle audit, version resource, licenses
```

## Restoring a backup

A backup is a complete database file in `<workspace>\backups\workspace-YYYYMMDD-HHMMSS.db`. To use one: create a new
folder, copy the backup file into it, rename the copy to `workspace.db`, then open that folder from the launcher.
(The program never replaces a database by itself.)

## Known limitations (Phase 1)

- Clicking a slice (or its legend row) filters the page by that category. "לא מוגדר" (tasks without a value) and
  "אחרים" (the smallest categories merged) cannot be clicked: the filters have no way to say "empty" or "these
  several". "Back one step" undoes only the last chart click; a filter changed by hand in the filter panel can no
  longer be taken back by it.
- Cancelled tasks are counted in "total tasks" but in none of the other cards (a tooltip says so), so the cards do
  not always add up to the total.
- A workspace whose `workspace.db` is write-protected opens without a message; the first save reports the problem.
- On a 1100 px wide window the default task-table columns scroll sideways (1366 px and wider fit).
- A path with two Hebrew folders in a row (for example `D:\מחקר\ישן`) is drawn with those two names in reverse order,
  which is how Unicode and Windows lay out a backslash between Hebrew words. The stored path and the tooltip are
  exact; only the picture is affected. (Fixing it would put invisible marks into text the user can copy.)
- The tasks page has its own search box next to the one in the window header; both edit the same search text.

- **Windows 10 on a clean machine is UNTESTED.** Development and all tests ran on Windows 11 x64 only.
- Hebrew texts were written by Claude. The owner (a native Hebrew speaker) reports wording problems as they
  are found; there has been no other review.
- The `בארכיון` column of an exported workbook is not read back: archived tasks come in as active tasks when the
  workbook is imported into a *new* workspace. Re-importing into the same workspace skips them as duplicates.
- Importing never updates existing tasks (by design); duplicates are skipped unless the user chooses otherwise.
- A workspace on a network drive or in OneDrive works but SQLite is not designed for it; the program warns and asks
  for confirmation (default: cancel). Two people must not open the same workspace at the same time: there is no
  shared (simultaneous) editing, no lock and no refresh of other people's changes. It is a requested next stage.
- Excel files are limited to 50,000 rows.
- No code signing: Windows SmartScreen may show a warning on first start of a downloaded exe.
