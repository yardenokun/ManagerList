# ResearchManager

A small, local, offline task manager for a research group. Hebrew-only, right-to-left, Windows desktop.
One program file (`ResearchManager.exe`), no installation, no Python, no database software, no internet.

**Status: Phase 1 (clean restart) is implemented and waits for approval. Nothing beyond Phase 1 exists.**
Requirements: [docs/PHASE1_SPEC.md](docs/PHASE1_SPEC.md) (the user's words). Design and contract: [docs/DESIGN.md](docs/DESIGN.md).

## What Phase 1 contains

- **Launcher:** create a workspace, open one, import a project from the Excel template, recent workspaces
  (kept as plain text; never opened or checked at start-up).
- **Workspace folder:** `workspace.db` (SQLite, the source of truth), `ResearchManager.xlsx` (refreshed on request),
  `workspace.json` (view settings), `backups\` (the newest 10, made when a workspace with changes is closed).
- **Three pages:** dashboard (13 filters, 7 summary cards, interactive donut with 11 groupings, urgent tasks with
  configurable ordering, compact task table), tasks (sortable, searchable, filterable, configurable columns, mark done,
  archive, open the linked folder, export the filtered tasks) and settings (12 sections: organisational structure,
  people, projects, task types, default steps, subjects and subtopics, statuses, priority orders, urgency rules,
  alerts and deadlines, paths and folders (with "back up now"), display).
- **Task dialog:** all listed fields, execution steps, save / save and add another / cancel.
- **Excel:** export all or filtered tasks, refresh the workspace workbook, import with preview, column mapping,
  duplicate handling and an approval step, a documented project template.
- **Windows:** every window and dialog has minimize / maximize / close and can be resized freely. The close button of
  the main window ends the program; "close workspace" in the sidebar returns to the launcher.

Screenshots (fictional demo data) are in [docs/screenshots](docs/screenshots).

## Verified status (what was actually run)

All of this ran on one machine: Windows 11 Home x64, 16 GB, 10 December 2026.

| Check | Result |
|---|---|
| `uv run pytest -q` (offscreen Qt) | 1595 tests, all passed, 0 failed, 0 skipped |
| `uv run ruff check .` | clean |
| `dist\ResearchManager.exe` | one file, 37.4 MB (37,390,918 bytes), SHA-256 in `dist\SHA256SUMS.txt` |
| Bundle audit (`packaging\build_check.py`) | OK: Qt Windows plugin, SVG, SQLite, Excel library, Hebrew translation, icon set present; no test code, no database files, no ssl / tkinter |
| `ResearchManager.exe --self-test` | passed (7 checks: SQLite, rules, Qt and icons, Excel round trip, backup and reopen, main window painting, no network modules loaded) |
| Start-up to first window (the exe, three runs) | 2.05 / 2.11 / 2.09 s |

**Not verified:** Windows 10 on a clean machine, native file dialogs (tests replace them), opening the exported
files in real Microsoft Excel, high-DPI scaling, a really unreachable network share, emoji rendering, a native Hebrew
speaker's review of the wording. The tests drive real Qt widgets without a display; a person has not yet clicked
through the finished exe.

## Run, test, build (developer machine)

Everything goes through [uv](https://docs.astral.sh/uv/). On this machine TLS only works with `UV_SYSTEM_CERTS=1`.

```
run.bat                          run from source
uv run pytest -q                 the test suite (offscreen Qt)
uv run ruff check .              lint (must stay clean)
build.bat                        tests + one-file exe + bundle audit + exe self-test  ->  dist\ResearchManager.exe
build.bat fast                   the same without the unit tests
dist\ResearchManager.exe --self-test --self-test-out result.txt
uv run python tools\make_demo_workspace.py <empty folder>     a FICTIONAL demo workspace (80 tasks)
```

Runtime dependencies: PySide6-Essentials, openpyxl, defusedxml. Nothing else is bundled; no network code is included.

## Layout

```
main.py                    start-up: launcher -> main window; --self-test
researchmanager/logic.py   pure rules (deadline states, progress, summaries, filters, grouping, urgency order)
researchmanager/db.py      SQLite schema and connection
researchmanager/repo.py    all reads and writes; Hebrew UserError messages
researchmanager/workspace.py   workspace folder, backups, recents, path warnings
researchmanager/excel.py   workbook export / import (no Qt)
researchmanager/selftest.py    what the exe checks about itself
researchmanager/ui/        Qt screens (one module per screen or toolkit part)
tests/                     pytest; tests/ui needs no display
tools/make_demo_workspace.py   developer tool, not part of the program
packaging/                 PyInstaller spec, bundle audit, version resource, licenses
```

## Restoring a backup

A backup is a complete database file in `<workspace>\backups\workspace-YYYYMMDD-HHMMSS.db`. To use one: create a new
folder, copy the backup file into it, rename the copy to `workspace.db`, then open that folder from the launcher.
(The program never replaces a database by itself.)

## Known limitations (Phase 1)

- The distribution chart reacts to the grouping selector and the filters, and shows details on hover; clicking a
  slice does not filter (the spec does not ask for it; easy to add if wanted).
- The Excel workbook is not created together with the workspace: it appears on the first export / "refresh workbook"
  (so that an existing file is never silently overwritten).
- Cancelled tasks are counted in "total tasks" but in none of the other cards (a tooltip says so), so the cards do
  not always add up to the total.
- A workspace whose `workspace.db` is write-protected opens without a message; the first save reports the problem.
- On a 1100 px wide window the default task-table columns scroll sideways (1366 px and wider fit).
- A path with two Hebrew folders in a row (for example `D:\מחקר\ישן`) is drawn with those two names in reverse order,
  which is how Unicode and Windows lay out a backslash between Hebrew words. The stored path and the tooltip are
  exact; only the picture is affected. (Fixing it would put invisible marks into text the user can copy.)
- The tasks page has its own search box next to the one in the window header; both edit the same search text.

- **Windows 10 on a clean machine is UNTESTED.** Development and all tests ran on Windows 11 x64 only.
- Hebrew texts were written by Claude and have not been reviewed by a native speaker.
- The `בארכיון` column of an exported workbook is not read back: archived tasks come in as active tasks when the
  workbook is imported into a *new* workspace. Re-importing into the same workspace skips them as duplicates.
- Importing never updates existing tasks (by design); duplicates are skipped unless the user chooses otherwise.
- A workspace on a network drive or in OneDrive works but SQLite is not designed for it; the program warns and asks
  for confirmation (default: cancel). Two people must not open the same workspace at the same time.
- Excel files are limited to 50,000 rows.
- No code signing: Windows SmartScreen may show a warning on first start of a downloaded exe.
