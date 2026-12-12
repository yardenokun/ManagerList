# מנהל-יסט (Manager-ist)

**מנהל-יסט** (manager + list) is a small, local, offline task and project manager for general use, not only for research.
Hebrew-only, right-to-left, Windows desktop. Its data stays on this computer and it never connects to the internet.
One program file (`Manager-ist.exe`), no installation, no Python, no database software. (The Python package in the source is
`manager_ist`; the list of recent workspaces is kept in `%LOCALAPPDATA%\Manager-ist`.)

**Status: Phase 1 (clean restart) is implemented and closed. The next phase (shared team board, import, templates, Word
documents) is planned in [docs/PHASE2_PLAN.md](docs/PHASE2_PLAN.md) and is built one stage at a time, each stage after the
owner's approval. Only stage 1.0, the shared-folder probe (see below), is approved and implemented. Nothing else of the next
phase exists, except two things the owner asked for directly on 2026-12-12: creating the folders of a task with explanation
files and ready formats (a part of stage 2.3, see "Folders of a task" below) and an Excel template for a list of tasks (an
extension of the Phase 1 import).**
Requirements: [docs/PHASE1_SPEC.md](docs/PHASE1_SPEC.md) and [docs/PHASE2_SPEC.md](docs/PHASE2_SPEC.md) (the user's words).
Design and contract: [docs/DESIGN.md](docs/DESIGN.md).

## What Phase 1 contains

- **Launcher:** "יצירת מנהל משימות חדש", "פתיחת מנהל משימות קיים" and the list
  "סביבות עבודה אחרונות" (kept as plain text; never opened or checked at start-up).
- **Workspace folder:** `workspace.db` (SQLite, the source of truth), `מנהל-יסט.xlsx` (created empty with the workspace, refreshed on request),
  `workspace.json` (view settings), `backups\` (the newest 10, made when a workspace with changes is closed) and, after
  it is first needed, `פורמטים\` (the ready formats for the folders of a task; not part of the backups).
- **Three pages:** dashboard (14 filters, 6 summary cards, interactive donut with 9 groupings (a click on a slice filters the page, a back button takes the last chart click back), urgent tasks with
  configurable ordering, compact task table), tasks (sortable, searchable, filterable, configurable columns, mark done,
  archive, open the linked folder, export the filtered tasks) and settings (12 sections, the last one is the password: people, projects, task types, default steps, subjects and subtopics, statuses, priority orders, urgency rules,
  alerts and deadlines, paths and folders (with "back up now"), display).
- **Task dialog:** all listed fields, save / save and add another / cancel. The execution steps are always visible beside the form
  (not in a tab), kept plain on purpose (few buttons): "+ שלב" adds a step, a tick marks it done, and "· 3/5" after the
  heading shows how many are done (the tooltip spells it out). Renaming, moving up or down and removing are in the menu of
  the right mouse button (or the menu key); Delete removes too. **Every removal asks first** ("הסרה" / "ביטול"): a step, a
  folder of the guide, a linked document or folder, and unticking in "התאמת שלבים"; the question names what goes and says
  that the files themselves are not deleted. A task itself is never deleted here (tasks are archived). Under the list, the
  selected step shows "מסמכים · <name of the step>" with "+ מסמך או תיקייה": several documents and folders per step (only
  their locations are kept, the files are never read or copied); a double click or Enter shows the folder in Explorer (for
  a document, the folder that holds it) and never runs a file, and the right mouse button offers "פתיחת התיקייה" and
  "הסרה מהשלב". Nothing is selected when a task is opened, so this part shows only after a click on a step. A new task
  starts with the steps of its type (the guide's stages for an engineering project, otherwise the type's default steps),
  which can be edited freely. The menu of the steps also offers "העתק שלבי ברירת מחדל של סוג המשימה", which adds the
  default steps that are missing. The button "התאמת שלבים" is always there: dark when the type has a guide, light grey and not
  clickable for any other type. The copying is the opposite: in the menu of a step row it stays and is greyed out for a type
  with a guide, and the menu of the empty space below the rows offers it only when it works. A
  new task also starts with today as the date it was received (it can be changed or cleared). The task's folder
  ("תיקיית המשימה") sits at the top, under the status: one button "בחירה ▾" offers "בחירת תיקייה קיימת…" and "תיקייה חדשה
  בשם המשימה…", with "פתיחה" and the box "יצירת תיקיות לפרויקט ולכל שלב" beside it (see "Folders of a task"). Choosing a
  single document is no longer offered here: documents belong to the steps. Saving a task with no folder asks "למשימה אין
  תיקייה. האם יש תיקייה למשימה?" (choose an existing folder / make a folder / no folder): not every task needs one. The
  question is skipped when any step of the task has a document or a folder. The responsible list ends with "אחר..." and the issuer and the enterer have a "+" button: each asks for
  the name of a new person. Three people are independent and optional: the **issuer** (נותן המשימה: who gave the task,
  e.g. a senior commander or a manager), the **enterer** (מזין המשימה: who put it into the system, not necessarily the
  issuer and not necessarily the one who does it) and the **responsible** (אחראי משימה). The enterer is chosen from the
  same people list and never filled in automatically (only "save and add another" carries it over to the next task of the
  same series, like the issuer); it has a filter, a grouping and an optional table column like the issuer, and
  it is in the Excel export and import.
- **Engineering projects (task type "פרויקט הנדסי"):** the type carries the owner's engineering-project guide: 12 stages
  (01-12) and 5 cross-cutting folders (00, 13-16). A new task of this type starts with the 12 stages as its steps, in the
  guide's order and without dates of their own (only the task has a deadline). Every row shows the Hebrew name and a "?":
  resting the mouse on it explains the stage, with its English name (for example "Specification & Plan"), its documents
  with their short English names (SOW, RFI, PDR, ...) and the guide's notes on it; English appears only there.
  "התאמת שלבים" opens the whole guide as one list: what is ticked is in the task. Unticking removes a stage or folder after
  one question (answered "ביטול", nothing changes); ticking adds it where the guide puts it. Quick choices "פרויקט מלא",
  "בלי רכש", "רכישת מוצר מדף"; their tooltip carries the guide's general advice. The chosen folders sit in a folded group
  "תיקיות רוחביות" under the steps: they hold documents and folders like a step but have no tick box and do not count in
  the progress. Nothing is created on disk unless the box "יצירת תיקיות לפרויקט ולכל שלב" is ticked (next bullet); otherwise
  only links are kept, as everywhere. A renamed stage keeps its explanation; steps typed by hand work as before. The
  explanations are drafts written from the guide, for the owner to check.
- **Folders of a task (requested 2026-12-12):** tick "יצירת תיקיות לפרויקט ולכל שלב" in the task dialog and save. A preview
  lists the project folder and one folder per step (what exists, what would be added, a tick per step to leave one out);
  only "יצירה ושמירה" makes a folder of the task ("שמירה בלי ליצור תיקיות" saves the task alone, "חזרה לעריכה" goes back;
  the first preview also makes the formats library, see below; when it cannot be made the preview says so in one line and
  only the explanation files are made). The project
  folder is the one in the field (an existing folder is used as it is) or, when the field is empty, a new folder named like
  the task inside a folder you pick. Every step gets a numbered folder, for example `04_מפרט ותוכנית עבודה` (the guide's own
  numbers for an engineering project, running numbers for steps typed by hand), linked to the step. A step of the guide also
  gets the file "הסבר על השלב.txt" (what is done in the stage, its documents, when to move on, the guide's notes) and copies of
  the ready formats of that stage; the cross-cutting folders get "הסבר על התיקייה.txt". Nothing is ever deleted, renamed or
  overwritten: what exists stays as it is and saving again adds only what is missing; a failed folder is reported and the
  next save makes only that one. The ready formats are kept in the folder `פורמטים` next to `workspace.db` (the settings
  section "נתיבים ותיקיות", button "פתיחת התיקייה" on the row "תיקיית הפורמטים", makes it the first time with general
  placeholder files named after the guide's documents, for example `תכולת עבודה (SOW).docx`, and a "הסבר על הפורמטים.txt").
  Put the organisation's own forms in the folder of the stage (`פורמטים\פרויקט הנדסי\04_מפרט ותוכנית עבודה`; for a step
  typed by hand or a type without a guide `פורמטים\<name of the type>\<name of the step without its number>`);
  sub-folders such as `דוגמאות` are not copied, and at most 100 files of 50 MB each go into one folder. A step that is linked
  to a numbered folder in the project folder keeps that folder, so saving again never makes a second one. Choosing an existing project folder with "בחירת תיקייה קיימת…" reads
  its numbered sub-folders (`05_רכש`) and offers to link them to the matching steps (a folder with no matching step can add
  one; dates such as `12.03.2024 ישיבה` are not taken for steps); nothing on disk changes, and there is no file listing in the
  program (a double click on a linked folder opens Explorer). When the parent folders of a typed project path do not exist
  they are created too, and the preview says so and counts them; a drive or share that is not there is refused. If the project
  folder cannot be made, nothing else is attempted and one message says why. Not verified: a real file server, OneDrive folders, paths near 260 characters on Windows 10.
- **Upgrading a workspace:** a workspace made by an earlier version is brought up to date when it is opened (version 2
  added "מזין המשימה", version 3 the documents and folders of the steps, version 4 the task type "פרויקט הנדסי" with its
  guide; a workspace that already has a type of that name keeps it, and the guide is attached to it). The write lock is taken first, then a copy of
  the old database is saved as `backups\old-v<old version>-<date>.db` (it is not one of the 10 rotating backups, so nothing deletes it, and the name of an existing
  file is never reused), the change is made in one transaction, and a notice names the copy. A workspace that cannot be
  written (write-protected, or locked by another program) is not touched and no copy is made. Older versions of the
  program refuse an upgraded workspace.
- **Settings password:** optional, per workspace (section "סיסמה"). While one is set the settings page shows only a lock
  screen until it is typed in; the choice is kept for the session. It guards the program, not the file: the database is
  not encrypted, so anyone with the workspace folder can bypass it. A lost password cannot be recovered in the program
  (delete the row `settings_lock` from the table `setting` of `workspace.db` with any SQLite tool). Adding a person from
  the task dialog does not need it.
- **Excel:** export all or filtered tasks, refresh the workspace workbook, import with preview, column mapping,
  duplicate handling and an approval step, a documented project template. The "הוספת משימה" button opens a menu:
  "משימה חדשה", "העלאת רשימת משימות מקובץ Excel…" and "הורדת תבנית לרשימת משימות…" (Ctrl+N still opens the new-task dialog;
  the template is also in the "ייבוא" menu). The template has the sheet "הוראות" (how to fill it, the status and priority
  names of the workspace, what is created and skipped) and the sheet "משימות" with the header row only, one task per row.
  Its columns, in order: שם המשימה (the only mandatory one), תיאור, סוג משימה, נושא, תת־נושא, פרויקט, נותן המשימה, מזין
  המשימה, אחראי משימה, משתתפים נוספים (names separated by ;), תאריך קבלה, תאריך התחלה, מועד יעד מקורי, מועד יעד נוכחי,
  תאריך השלמה, עדיפות, סטטוס, שלבי ביצוע (one step per line in the cell, a done step starts with "✓ "), הערות, תיקייה.
- **Colours:** a button in the sidebar (and one on the launcher) switches the whole program between the light theme and a dark grey one; the choice is remembered in `%LOCALAPPDATA%\Manager-ist\app_settings.json`. The native Windows file and folder pickers are drawn by Windows; they were not looked at in the dark theme.
- **Windows:** every window and dialog has minimize / maximize / close and can be resized freely. The close button of
  the main window ends the program; "close workspace" in the sidebar returns to the launcher.
- **No administrator rights needed:** the exe asks Windows for none (manifest `asInvoker`, checked by every build), uses no
  registry, `Program Files` or services, and writes only to the workspace folder you choose, to `%LOCALAPPDATA%\Manager-ist`
  (the recent list, the theme) and to `%TEMP%` (the one-file exe unpacks itself there when it starts); the only other things it
  ever writes are the folders and files of "Folders of a task" (only after you confirm the preview, only in the project folder
  you point at), the small test files of the shared-folder probe, into the folders you point that probe at, and (command line
  only, no console, no `--out`) a copy of the probe's report in `%LOCALAPPDATA%\Manager-ist\probe-report-<time>.txt`.

Screenshots (fictional demo data) are in [docs/screenshots](docs/screenshots) (`task_dialog_project_new.png`,
`task_dialog_project.png` and `stage_picker.png` show an engineering project; `task_dialog_folders_box.png` the box that
makes the folders, `folders_preview.png` the preview shown before anything is made, `add_task_menu.png` the add menu).

## Shared-folder probe (stage 1.0 of the next phase)

A built-in test that finds out, before anything is built, whether a shared team board could work on the organisation's file
server, and writes a Hebrew report that can be saved and sent to IT. It is stage 1.0 of [docs/PHASE2_PLAN.md](docs/PHASE2_PLAN.md)
and changes no workspace data. Two ways to run it, with the same four suites (1 permissions and the board folder, 2 speed with
2,000 small files, 3 how soon a file made on one PC is seen on another, 4 a write loop for a network-cable pull drill):

- the launcher tile "בדיקת תיקייה משותפת" (a dialog: "עצירה" keeps the report of what was done, and closing the window during a run
  asks first);
- `Manager-ist.exe --probe <folder> [--scratch <folder>] [--suites 1,2,3,4] [--role start|answer] [--seconds N] [--recheck 60,600] [--out <file>]`.
  `--probe` is required in every run (also without suite 1), `--scratch` for suites 2 to 4; defaults: suites 1, role start, 120
  seconds, recheck 60 (`--recheck` is a list of delays in seconds after the write loop of suite 4 at which the folder is
  listed again, to catch writes that complete late). The exe has no console, so it prints nothing and the prompt returns at
  once: run `start /wait "" Manager-ist.exe --probe ... --out report.txt` and read `echo %ERRORLEVEL%` (0 no check failed;
  1 a check failed, which includes the expected "board not hardened" of a plain Modify folder and a viewer or an account with Full control
  on the folder; 2 usage error, nothing printed; 3 the report could not be written to the `--out` file). The report goes to the `--out` file; without it a console-less run saves a copy in
  `%LOCALAPPDATA%\Manager-ist\probe-report-<time>.txt`.

It writes test files only where you point it: suite 1 a few tiny files and empty folders under `<folder>\_probe\<computer>-<user>\`
(it tries to delete them again; in a hardened folder the deletion is refused and they stay until an administrator deletes
them), suites 2 to 4 into the scratch folder (deleted at the end). It remembers no path and keeps no settings (no recents
entry); the report is saved only where you ask, with the dialog's save button or `--out` (plus the copy described above). The
file server is reached only through ordinary Windows file calls (Python's standard `ctypes`) and one query for the share's
settings (`NetShareGetInfo`); no internet, no sockets of our own. A Hebrew hand-over for the organisation's IT administrator,
with the permission recipe, is in [docs/PROBE_FOR_IT.md](docs/PROBE_FOR_IT.md).
**Status: implemented in stage 1.0; NOT yet run against a real file server.** What was checked, and what was not, is in the
table below.

## Verified status (what was actually run)

All of this ran on one machine: Windows 11 Home x64, 16 GB, 11 and 12 December 2026.

| Check | Result |
|---|---|
| `uv run pytest -q` (offscreen Qt, run by `build.bat`) | 2230 tests collected; pytest exited 0 and its progress output shows no failed, errored or skipped test |
| `uv run ruff check .` | clean |
| `dist\Manager-ist.exe` | one file, 37.8 MB (37,805,510 bytes), SHA-256 `389071da59bef79ae4a941967a77dad3c8d5eb3bc60c1a7254b43e18fd551fce` (also in `dist\SHA256SUMS.txt`) |
| Bundle audit (`packaging\build_check.py`) | OK: Qt Windows plugin, SVG, SQLite, Excel library, Hebrew translation, icon set (48 icons) present; no test code, no database files, no ssl / tkinter |
| `Manager-ist.exe --self-test` | passed (8 checks: SQLite, rules, Qt and icons, Excel round trip, backup and reopen, main window painting, the probe's Win32 calls, no network modules loaded) |
| Without administrator rights | the test session was not elevated (Medium integrity), so tests, build, exe self-test and start-up all ran without them; creating a workspace in `C:\Program Files` or `C:\Windows` gives a Hebrew message and leaves nothing behind; a read-only database of the current version opens and a save gives a Hebrew message (an older read-only one cannot be upgraded and is refused with a message, leaving no copy) |
| Start-up to first window (the exe, three runs) | 2.31 / 2.30 / 2.28 s (this build, measured right after it was made, in a temporary settings folder, by polling for the exe's window title; the previous builds measured 2.36 / 2.41 / 2.39 s, 2.23 / 2.28 / 2.28 s, 2.64 / 2.42 / 2.53 s, 2.32 / 2.29 / 2.26 s and 2.25 / 2.18 / 2.20 s, and an early one 1.4 s, on the same PC with a different way of polling, so the small difference is not a proven slowdown; the causes of the differences were not investigated; the probe is imported only when it is used, not at start-up) |
| Dark theme in the exe | the exe started in the remembered dark theme (dark window and title bar); the theme button of the launcher was clicked in the real exe through UI Automation: window and title bar switched to dark and back and the choice was saved (to a temporary settings folder). The main window of the exe is painted in both themes by `--self-test`. Looked at on this PC only (Windows 11); checked on an earlier build and not repeated on this one |
| Name of the exe | Windows shows the Hebrew product name in the file properties and `Manager-ist.exe` as the original file name; the launcher window title is "מנהל-יסט"; a copy renamed to `מנהל-יסט.exe` also ran and passed its self-test (checked on the previous build; the file name does not matter to the program) |
| Stage 1.0: shared-folder probe | Covered by its own tests (some inject Win32 error codes instead of using a real server). Run by hand on this PC against local NTFS folders only, one non-elevated account: a hardened layout made with built-in groups, a plain Modify folder and a folder with an explicit deny. The permission lines of `docs/PROBE_FOR_IT.md` ran without error on empty throw-away folders (nothing was written inside them). The finished exe was run once with `--probe` (suites 1, 2 and 4) on empty throw-away local folders: exit code 1 (the expected "board not hardened" of a plain folder), a Hebrew report written to `--out`, both folders empty afterwards; a wrong suite number and a missing `--out` folder gave exit code 2. NOT run: a real file server, share-level permissions, a second Windows account, two real PCs, a real cable pull, Windows 10; Ctrl+C in a console (emulated with an interrupt only); the probe dialog was not clicked in the finished exe (tested offscreen) |

**Not verified:** the shared-folder probe against a real file server, a second Windows account, two real PCs and a real cable pull (none was
available), and the exact claims of `docs/PROBE_FOR_IT.md` that need them (stated there), the upgrade of an older workspace and its notice, the "+" button of the enterer, the steps with their documents and folders in the task dialog, and the engineering project (the stages a new task starts with, "התאמת שלבים", the "?" explanations, the folders group, the menu of the right mouse button and the removal questions), in the finished exe (they were tested with real widgets offscreen and on databases made by the previous code, not clicked in the exe); the one-time copy before an upgrade runs on the GUI thread and was not measured on a large database or a network folder; Windows 10 on a clean machine, a managed computer's own rules (software allow-lists, a blocked or read-only `%TEMP%`, SmartScreen or antivirus on an unsigned exe), native file dialogs (tests replace them), opening the exported
files in real Microsoft Excel, high-DPI scaling, a really unreachable network share, emoji rendering. The tests drive real Qt widgets without a display; a person has not yet clicked
through the finished exe. The new people prompt ("אחר..." and the "+" button), the folder question, the "בחירה ▾" button, the step lists with their documents and folders (add, open, remove after a question, reorder from the menu, save and reload) and the settings password lock screen were tested with real widgets offscreen (the question boxes and the native pickers are replaced by test doubles, the text box itself is tested for real) but not clicked in the finished exe.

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

Runtime dependencies: PySide6-Essentials, openpyxl, defusedxml. Nothing else is bundled. No internet and no sockets of our
own: the optional probe reaches a file server only through ordinary Windows file calls and one share-settings query.

## Layout

```
main.py                        start-up: launcher -> main window; --self-test; --probe (the probe without a window)
manager_ist/logic.py           pure rules (deadline states, progress, summaries, filters, grouping, urgency order)
manager_ist/db.py              SQLite schema and connection
manager_ist/repo.py            all reads and writes; Hebrew UserError messages
manager_ist/workspace.py       workspace folder, backups, recents, path warnings
manager_ist/excel.py           workbook export / import (no Qt)
manager_ist/catalog.py         the guide of a task type: stages, folders and their explanations (no Qt)
manager_ist/folders.py         the numbered folders of a task, their explanation files, reading an existing project folder (no Qt)
manager_ist/formats.py         the formats library next to workspace.db and the .docx writer of its starter files (no Qt)
manager_ist/winfile.py         Win32 file calls for the probe (ctypes, worker threads only)
manager_ist/probe.py           the four probe suites and the Hebrew report (no Qt)
manager_ist/selftest.py        what the exe checks about itself
manager_ist/ui/                Qt screens (one module per screen or toolkit part; probe_dialog.py is the probe dialog,
                               steps_editor.py the steps of the task dialog, stage_picker.py "התאמת שלבים",
                               folders_dialog.py the preview before the folders of a task are made)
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
  exact; only the picture is affected. (Fixing it would put invisible marks into text the user can copy.) The lists of
  documents of a step and their tooltips are the exception: they show such paths in order, because the exact path is
  kept apart from the text that is drawn. (Before this version the tooltip of such a row showed the folders reversed.)
- The documents and folders of a step are kept in the database and shown in the task dialog only: the Excel export, the
  workspace workbook and the import do not carry them. Neither do the cross-cutting folders of an engineering project
  nor the link of a step to the guide, so a task imported from Excel has plain steps without a "?". A step whose name is emptied is dropped when the task is saved,
  together with its links (the same as removing the step); the files themselves are never touched.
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
