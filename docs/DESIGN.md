# מנהל-יסט (Manager-ist) — Phase 1 design (the contract the modules are built against)

Requirements: `docs/PHASE1_SPEC.md` (the user's words; they win over this file). This file only decides
*how*, keeps the code small, and fixes the interfaces between the modules.

## 0. Principles
- **Small and plain.** Plain functions and a few classes. No plugin systems, registries, base-class hierarchies,
  dependency injection, event buses, "managers", config frameworks. If a helper has one caller, inline it.
  Target: the whole app in about 15 modules, none above ~700 lines, readable by an engineer who knows Python.
  **This target is exceeded and is not edited here.** Before stage 1.0 the package already had 20 modules (not counting
  `__init__.py` and `main.py`); stage 1.0 added three more (`winfile.py` about 280 lines, `probe.py` about 980,
  `ui/probe_dialog.py` about 390), and the step catalog of a task type three more (`catalog.py` about 230,
  `ui/steps_editor.py` about 545, `ui/stage_picker.py` about 300; the steps editor left `ui/task_dialog.py`), and the
  folders of a task three more (`folders.py` about 335, `formats.py` about 160, `ui/folders_dialog.py` about 165; the
  steps editor is now about 575 lines and `ui/task_dialog.py` about 800), 29 in all; `probe.py` is the largest module
  of the package. `docs/PHASE2_PLAN.md` section 7 lists raising the budget among the rule amendments the
  owner still has to approve (before stage 1.3).
- **No future code.** Nothing for phases 2+ (no workflow/approval/Gantt/AI/email/resources tables, no empty
  modules, no unused parameters, no placeholder pages).
- SQLite is the only source of truth of a workspace (a shared board, planned from stage 1.2, has another: see CLAUDE.md
  rule 2). Excel is an export/import format (plus the workspace workbook snapshot).
- All user-visible text is Hebrew, written as normal string literals next to the widget code. Code, comments and
  docs are English. Latin text in the UI is allowed only for file names/paths/units/acronyms (shown LTR).
- Python 3.12, PySide6-Essentials 6.8.3 (no Qt Charts: the donut is QPainter), stdlib sqlite3 (and ctypes, for the probe
  of section 9), openpyxl 3.1.5 (+defusedxml). No other runtime dependency. No internet, telemetry, auto-update or AI, and
  no sockets of our own; the corporate file server is reached only through ordinary Windows file calls (SMB is done by
  Windows). That is the wording of CLAUDE.md rule 4. No C/JS needed.
- Run everything through uv: `set UV_SYSTEM_CERTS=1`, `uv run pytest -q`, `uv run ruff check .` (line length 110).

## 1. Module map
```
main.py                       entry point; `--self-test` runs manager_ist/selftest.py (used on the built EXE);
                              `--probe <folder>` runs the shared-folder probe without a window (section 9)
manager_ist/
  selftest.py                 9 checks of the packaged exe: SQLite, rules (with the password hash), Qt plugins and icons, Excel,
                              backup, main window, the probe's Win32 calls, every module of the package imports, no network modules
  winfile.py                  Win32 file calls for the probe (ctypes, workers only)
  probe.py                    the four probe suites and the Hebrew report (no Qt)
  logic.py                    Pure rules + TaskRow/Filters dataclasses (read it first)
  cycles.py                   recurring tasks: the next date of a cycle, the wording "כל 2 חודשים" (no Qt, no sqlite)
  today.py                    the "tasks for today" list and the once-a-day rule, "me" (no Qt, no sqlite)
  catalog.py                  the built-in step catalogs of task types: the stages and folders of the engineering
                              project guide with their explanations (data only, no Qt)
  folders.py                  the folders of a task: numbering, plan / look / create, reading an existing project folder
                              (no Qt, no sqlite; section 10)
  formats.py                  the formats library (starter .docx files, the folder next to workspace.db) and the .docx
                              writer (no Qt; section 10)
  step_formats.py             the formats and examples attached to the steps of a task type: copying them into the
                              formats library, what an attached file or folder holds (no Qt; section 10)
  db.py                       schema, create/connect/header check, default data
  repo.py                     class Repo: all SQL
  workspace.py                workspace folder, backups, recents, path warnings
  excel.py                    xlsx export / workbook refresh / import parsing; the task-list template
  mailing.py                  the Outlook drafts: the text and HTML of a message, and the .eml writer (no Qt; section 6a)
  report.py                   the personal report: a person's open tasks, their order, the Excel file (no Qt; section 6)
  org.py                      the organisational tree, the users with their personal codes, the recovery key, the login lockout and
                              which tasks a user is shown (no Qt; section 11)
  ui/app.py                   QApplication setup (RTL, Hebrew Qt strings), light theme, icons
  ui/widgets.py               message boxes, file pickers, date field, LTR label, worker thread
  ui/context.py               AppContext (workspace, repo, shared filters, cached rows)
  ui/launcher.py              workspace launcher window
  ui/filters.py               FilterPanel
  ui/task_table.py            TaskTable widget (deadline chips, progress bars)
  ui/donut.py                 DonutChart widget
  ui/dashboard.py             DashboardPage
  ui/tasks_page.py            TasksPage
  ui/task_dialog.py           TaskDialog (add / edit): form + tabs on one side, the steps with their documents always visible beside it
  ui/folders_dialog.py        FoldersDialog: the preview shown before the folders of a task are made (section 10)
  ui/steps_editor.py          StepsEditor: the steps of the dialog (folders group, menu of the right button, documents)
  ui/updates_tab.py           UpdatesTab: the journal of updates of a task, by date and by step (section 10b)
  ui/stage_picker.py          StagePicker ("התאמת שלבים": ticked = in the task); the delegate that draws "?" on a row; TypeStepPicker (the same for the default steps of a type)
  ui/settings_steps.py        the section "שלבי ברירת מחדל": the steps of a task type, their mode, folder name and formats (section 10)
  ui/type_folders.py          the question about the folders of the steps of a type, and its answer for `folders.plan_type_steps` (section 10)
  ui/settings_page.py         SettingsPage (13 sections, behind an optional password lock screen)
  ui/settings_org.py          the section "מבנה ארגוני ומשתמשים": the tree of units, the people with unit, role and code (section 11)
  ui/login_dialog.py          the login window, "שכחתי את הקוד", the window of the recovery key, `log_in(workspace, parent)` (section 11)
  ui/settings_lists.py        the list editors the settings sections are made of
  ui/settings_ranks.py        the section "דרגות נותני משימה": one rank number per person (section 4, "Rank of the task giver")
  ui/excel_ui.py              import wizard, export/refresh dialogs, the "הוספת משימה" menu (new task / upload a list / template)
  ui/mail_ui.py               "שמירת טיוטה ל־Outlook...": asks where to save, writes the draft in a worker thread, never opens it (6a)
  ui/person_report.py         the window "דוח משימות לאדם": table with drag-to-reorder, saved order, Excel export (section 6)
  ui/probe_dialog.py          the "בדיקת תיקייה משותפת" dialog: runs probe.run in a worker thread (section 9)
  ui/today_dialog.py          TodayDialog: "משימות להיום" (non-modal, once a day, with the window's own switch and "me")
  ui/main_window.py           MainWindow: right sidebar, header, page stack
tools/make_demo_workspace.py  dev tool: builds a clearly-marked FICTIONAL demo workspace (not shipped, not in the UI)
tests/                        pytest + pytest-qt (offscreen), conftest.py with fixtures
packaging/Manager-ist.spec, build.bat, run.bat
```
Pages are ordinary widgets: `DashboardPage(ctx, parent=None)`, `TasksPage(ctx, parent=None)`,
`SettingsPage(ctx, parent=None)`. They refresh themselves when `ctx.data_changed` / `ctx.filters.changed` fire.

## 2. Workspace on disk (spec §9)
```
<folder chosen by the user>/
  workspace.db          SQLite (authoritative)
  workspace.json        workspace-specific UI preferences + workbook sync state (NOT authoritative; recreated
                        with defaults if missing or corrupt): {"task_columns": [...], "group_by": "status",
                        "workbook": {"signature": "...", "refreshed_at": "...", "stale": true}}
  מנהל-יסט.xlsx          the management workbook (created empty with the workspace, then by explicit refreshes)
  backups/              workspace-YYYYMMDD-HHMMSS.db (sqlite backup API, newest 10 kept)
                        old-v<N>-YYYYMMDD-HHMMSS.db (a copy made before an upgrade from version N; never rotated or deleted)
  פורמטים/               the formats library (section 10): made on first use, not part of the backups
```
Domain settings that change computed results (warning days, urgency rules, urgent-list size) live in the DB table
`setting` so they travel with the database and its backups; pure view preferences live in `workspace.json`.
App-level data (recent workspaces, the colour theme) lives in `%LOCALAPPDATA%\Manager-ist\app_settings.json`. The EXE, that file,
the workspace folders and the project folders are independent: replacing the EXE never touches data.
No administrator rights are needed anywhere: the exe's manifest is `asInvoker` (audited by `build_check.py`), and the
program writes only to the chosen workspace folder, `%LOCALAPPDATA%\Manager-ist` and `%TEMP%` (PyInstaller's unpacking),
plus the probe's small test files in the folders the user points it at (section 9) and, after the preview of a task's
folders is confirmed, the project folders the user points at (section 10).

### Packaging and release (`packaging/`, `build.bat`)
- **Two outputs of one build** (`packaging/Manager-ist.spec`): the one-file `dist\Manager-ist.exe`, and the same program as a
  folder, `dist\Manager-ist\Manager-ist.exe` beside `_internal\`, which `build_check.py` zips into `dist\Manager-ist.zip`
  (one top folder, `Manager-ist\`). PHASE1_SPEC section 4 prefers a single executable and allows a portable folder "only when
  justified and approved by the user"; the justification is measured (README, "Version 1.0.0"): on the build PC the folder starts
  in 0.4 to 0.7 s against 2.1 s, because a one-file exe unpacks about 100 files (57 MiB) into `%TEMP%` and has every one of them
  virus-scanned at every start, and Avast stopped every fresh copy of the one-file exe (a ten-line PyInstaller hello world
  included) while it ran fresh copies of the folder in normal use. The exe stays the default and the folder is an addition the
  owner may take or leave; the approval is the owner's.
- **Nothing network-capable or process-spawning is bundled, by absence** (CLAUDE.md rule 4). The spec's `EXCLUDES` take out
  `socket`, `select`, `ssl`, `http`, `urllib.request`, `ftplib`, `smtplib`, `xmlrpc`, `email`, `asyncio`, `subprocess`,
  `multiprocessing`, `bz2`, `lzma`, `tarfile`, the interpreter shells and the defusedxml parts that only `defuse_stdlib()` loads;
  each name was decided from PyInstaller's import graph (the importers that remain are delayed, optional or lookup-only), the
  exe went from 414 to 312 Python modules and from 6 to 3 binaries that import `ws2_32.dll` (`python312.dll`, `Qt6Core.dll` and
  OpenSSL's `libcrypto-3-x64.dll`, which stays because `hashlib.pbkdf2_hmac` of the lock screen needs `_hashlib.pyd`; a pure
  Python PBKDF2 would drop both but is about four times slower, so the owner has to choose). `build_check.py` keeps the same names
  as `FORBIDDEN_MODULES` and fails the build when one comes back; `tests/test_packaging.py` runs the spec against a fake
  PyInstaller and also scans every import of our own code (delayed ones too) for an excluded name, because the exe's own import
  check sees only top-level imports. The self-test (inside the exe) imports every module of the package, so an exclude that took
  away something needed fails the build instead of a user.
- **The audit reads the manifest the spec writes**, because a one-file exe cannot be listed as a folder: required parts (Qt
  platform plugin, SVG, SQLite, Hebrew translation, icons, `_hashlib` and `libcrypto` for the password hash), forbidden parts,
  all modules of `manager_ist` present, no UPX, an `asInvoker` manifest in both exes (so no UAC prompt). The folder form is made
  of the very same lists (a test says so), so the manifest covers it too.
- **What an unpacked start costs** is the reason for the spec's `unused()` filter (145 of 245 files and 32 of 89 MiB dropped: the
  software OpenGL DLL, Qt's translations, the Direct2D platform, the image plugins other than ico and svg, the TUIO plugin that
  alone needed `Qt6Network.dll`, and the Universal CRT stubs that Windows 10 and 11 have of their own). Dropping the CRT stubs was a
  judgement call (undo: remove them from `UNUSED` and from `FORBIDDEN` in `build_check.py`).
- **`packaging/oscheck_hook.py`** is a PyInstaller runtime hook that runs before any Qt DLL loads and shows a Hebrew message on a
  Windows below build 16299 (Windows 10 1709, the highest minimum version of any function that a bundled DLL imports; the message
  names 1809, which is what Qt 6.8's documentation states). Its decision was tested with faked build numbers, never on a real
  old Windows.
- **Release**: tested on the delivery route, not on the build output: the zip is copied fresh, unzipped with a different tool than the
  one that made it and run in an environment with no Python (`PATH` of System32 and Windows only, no `PYTHON*`/`UV_*`). A file that
  Avast had already let run on the build PC passed while a byte-identical fresh copy was stopped, so a self-test run from `dist\` proves
  nothing about a copy that an upload delivers. The release branch `release-1.0.0` holds only the two files and `SHA256SUMS.txt`.
- **Not done, by choice**: a custom PyInstaller bootloader (no C compiler on the build PC, and a different hash would not change
  what a behaviour heuristic sees), UPX or any packer (it raises detections), a code-signing certificate (none available; it is the
  usual real fix and the owner's to buy), and uploading anything to an online scanner.

## 3. Database (`db.py`, user_version = 7, application_id = 0x52444D31)
Pragmas on every connection: `foreign_keys=ON`, `journal_mode=DELETE` (no -wal files: friendlier to cloud/network
folders), `synchronous=FULL`, `busy_timeout=5000`. Connections are used on the GUI thread only. Dates are ISO
`YYYY-MM-DD` text guarded by `CHECK(x IS NULL OR date(x) IS x)`; timestamps `YYYY-MM-DDTHH:MM:SS` local time text.
All tables are `STRICT`. Restricting foreign keys; a lookup item in use is archived, and deleted only through `Repo.delete_item`
(section 4).
```sql
setting(key TEXT PRIMARY KEY, value TEXT NOT NULL)                 -- workspace_name, warn_days, urgency_rules (json list),
                                                                   -- urgent_limit, settings_lock (the PBKDF2 hash of the
                                                                   -- settings password; absent = no password)
-- one shape for every simple list: id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, sort INTEGER NOT NULL,
-- archived INTEGER NOT NULL DEFAULT 0 CHECK(archived IN (0,1)), CHECK(trim(name) <> '')
subject, task_type, priority                                     -- (+ the extras below)
task_type   (+ catalog TEXT NOT NULL DEFAULT '')                 -- key of a built-in catalog (catalog.CATALOGS), '' = none
status      (+ kind TEXT NOT NULL CHECK(kind IN (<logic.STATUS_KINDS>)),
              recurring INTEGER NOT NULL DEFAULT 0 CHECK(recurring IN (0,1)))  -- the status of a recurring task
project     (+ folder TEXT NOT NULL DEFAULT '')   -- no longer used by the program (P1): the table stays, nothing reads or writes it
subtopic    (+ subject_id INTEGER NOT NULL REFERENCES subject; UNIQUE(subject_id, name) instead of UNIQUE(name))
person      (id, name NOT NULL UNIQUE, archived, sort,
             issuer_rank INTEGER CHECK(issuer_rank IS NULL OR issuer_rank >= 1),  -- 1 = the most senior task giver, ties allowed
             unit_id REFERENCES org_unit,        -- the unit of a user of the workspace (section 11)
             role TEXT CHECK(role IS NULL OR (role IN ('branch_head','section_head','team_head','member') AND unit_id IS NOT NULL)),
             code_hash TEXT NOT NULL DEFAULT '' CHECK(code_hash = '' OR role IS NOT NULL))  -- never the code itself
org_unit    (id, parent_id REFERENCES org_unit, name TEXT COLLATE NOCASE NOT NULL, root_folder TEXT NOT NULL DEFAULT '',
             sort INTEGER NOT NULL, UNIQUE(parent_id, name))      -- the local organisational tree
person_task_order(person_id REFERENCES person ON DELETE CASCADE, task_id REFERENCES task ON DELETE CASCADE,
             position INTEGER NOT NULL, PRIMARY KEY(person_id, task_id))  -- the order a person gave his tasks in his report
task_type_step(id, type_id REFERENCES task_type ON DELETE CASCADE, position INTEGER, title TEXT NOT NULL,
               mode TEXT NOT NULL DEFAULT 'auto' CHECK(mode IN ('auto','suggested')),  -- added to every task / only offered
               folder_name TEXT NOT NULL DEFAULT '')           -- the folder the step may get in the folder of the task
type_step_format(id, type_step_id REFERENCES task_type_step ON DELETE CASCADE, position INTEGER NOT NULL,
               rel_path TEXT NOT NULL CHECK(trim(rel_path) <> ''), UNIQUE(type_step_id, rel_path))
                                                               -- a file or folder copied into the formats folder of the workspace
task(id INTEGER PRIMARY KEY, title TEXT NOT NULL CHECK(trim(title)<>''), description TEXT NOT NULL DEFAULT '',
     notes TEXT NOT NULL DEFAULT '', folder TEXT NOT NULL DEFAULT '',
     type_id, subject_id, subtopic_id, project_id,   -- notes, project_id and received_date are hidden (P1): never on the form,
                                                     -- never written by save_task (a saved task keeps what it has), not in Excel
     issuer_id,            -- who gave the task (a manager, a commander)
     enterer_id,           -- who put it into the system: its own field, not the issuer, never filled in automatically
                           -- ("save and add another" keeps it for the next task of the series, like the issuer)
     responsible_id,
     priority_id           -- all nullable FKs
     status_id INTEGER NOT NULL REFERENCES status,
     received_date, start_date, original_due, current_due, completed_date,   -- nullable ISO dates
     recurrence_every INTEGER CHECK(NULL OR 1..3650), recurrence_unit TEXT CHECK(NULL OR 'day','week','month'),
                           -- a recurring task comes back every N days/weeks/months: both set, or neither;
                           -- the program never advances it by itself ("למחזור הבא" is the user's button)
     created_at TEXT NOT NULL, updated_at TEXT NOT NULL, archived_at TEXT)
task_person(task_id REFERENCES task ON DELETE CASCADE, person_id REFERENCES person, PRIMARY KEY(task_id, person_id))
                                                                   -- additional participants (not the responsible one)
task_step(id, task_id REFERENCES task ON DELETE CASCADE, position INTEGER NOT NULL, title TEXT NOT NULL,
          done INTEGER NOT NULL DEFAULT 0 CHECK(done IN (0,1)),
          kind TEXT NOT NULL DEFAULT 'step' CHECK(kind IN ('step','folder') AND (kind = 'step' OR done = 0)),
          ref TEXT NOT NULL DEFAULT '',                          -- catalog entry "<catalog>/<code>", '' = typed by hand
          due_date, done_date CHECK(done_date IS NULL OR done = 1),  -- nullable ISO dates; ticking sets done_date to today
          type_step_id REFERENCES task_type_step ON DELETE SET NULL)  -- the step of the task type it was made from
step_document(id, step_id REFERENCES task_step ON DELETE CASCADE, position INTEGER NOT NULL,
              path TEXT NOT NULL CHECK(trim(path) <> ''))        -- the documents and folders linked to a step
task_update(id, task_id REFERENCES task ON DELETE CASCADE,       -- schema 7: an update of the follow-up log of a task
            step_id REFERENCES task_step ON DELETE SET NULL,     -- NULL = the task as a whole (or a step that was removed)
            former_step TEXT NOT NULL DEFAULT '',                -- the title the step had when it was removed, else ''
            day TEXT NOT NULL CHECK(date(day) IS day),           -- the day the update is about, chosen by the user
            text TEXT NOT NULL CHECK(trim(text) <> ''),          -- free text, at most 5,000 characters (UPDATE_LIMIT)
            created_at TEXT NOT NULL)                            -- indexes task_update_task(task_id, day, id), task_update_step(step_id)
```
`step_document.path` is a location only, like `task.folder`: it is stored as typed or picked, never checked, read,
copied or opened by the program except through "פתיחה" (Explorer on the folder, never the file). `save_task` makes the
steps of a task the list it is given, **keeping the identity of a step**: a step dict with the `id` of one of the task's steps
is updated in place (position, title, done, kind, ref, dates; its documents are replaced), a dict without a valid id is a new
step, and a step that is not in the list is deleted with its documents. This is what keeps an update tied to its step through
a rename, a reorder and every later save (before schema 7 every save gave all steps new ids). The steps editor carries the id
of each row from `get_task` to `save_task`. A step that goes (or becomes a folder) first copies its title into `former_step` of
its updates, then the link is cut (`ON DELETE SET NULL`): the updates are never deleted with a step and are shown as
"<title> (שלב שהוסר)".
A `folder` row is a cross-cutting folder of a catalog (a place for documents, not work): it is never done, not counted in
the progress, not exported to Excel and cannot be ticked. `ref` only names the catalog entry; its explanation is read
from `catalog.py` when it is shown (never stored), so a renamed step keeps its "?"; showing the "?" writes nothing (the folders box of section 10 does the writing).
Create indexes only where a query needs them (task.status_id, task.current_due, task_step.task_id, step_document.step_id).
**Defaults seeded into every new workspace (configuration, not data):** 7 statuses (טרם החל / ממתין לאישור / בתהליך /
מעוכב / הושלם / בוטל with kinds not_started / waiting / in_progress / blocked / done / cancelled, and מחזורי: in_progress,
recurring), 5 priorities (מיידי,
גבוה, בינוני, נמוך, ללא דחיפות), the 12 task types of the owner's list (2026-12-13: משימה כללית, ניהול פרויקט,
ניהול ניסויים, בחינה, ביקורת, רכש, מכרז, אחזקה, מנהלה, משימה אישית, תיעוד ודוחות, קביעת פגישה; this replaces the 10
starter types of spec §14) with the 6 default steps for ניהול ניסויים; ניהול פרויקט carries the catalog `engineering_project`
(no default steps: a new task of this type starts with the 12 stages of the guide; folders are added in "התאמת שלבים"), `warn_days=3`,
`urgency_rules=logic.DEFAULT_URGENCY`, `urgent_limit=8`. **No** people, subjects, projects or tasks:
nothing organisational is hard-coded and real workspaces never contain demo data. An existing workspace keeps the
lists it has (they are the user's data and editable in settings); only new workspaces get these defaults.
**Opening never creates or replaces a database**: `open` uses SQLite URI `mode=rw` (fails if the file is missing);
only `create` uses `mode=rwc`, and only for a path that does not exist yet (build in `workspace.db.creating`,
integrity-check, then `os.replace`/rename).
**Schema versions.** `SCHEMA` always describes the newest version (new workspaces get it directly); `db._UPGRADES` maps
each version to the statements that turn the previous one into it. Version 1 -> 2 added `task.enterer_id` (nullable,
so every old row stays valid) and its index; version 2 -> 3 added the `step_document` table and its index (no old row
changes); version 3 -> 4 added `task_type.catalog`, `task_step.kind` and `task_step.ref` (every old step stays a typed
step) and the type of each catalog at the end of the list, or, when a type of that name already exists, gives that type
the catalog; version 4 -> 5 adds the types of the owner's list that the workspace lacks, at the end (no type is renamed,
moved, un-archived or removed, so "תחזוקה" stays next to the new "אחזקה"), and attaches the engineering guide to
ניהול פרויקט (a version-4 workspace's פרויקט הנדסי keeps its guide too: its tasks and their steps are untouched); version
5 -> 6 (2026-12-13) adds every column and table above that section 3 marks as new: `status.recurring`, `task.recurrence_*`,
`task_step.due_date/done_date/type_step_id`, `person.issuer_rank/unit_id/role/code_hash`, `task_type_step.mode/folder_name`
and the tables `org_unit`, `person_task_order`, `type_step_format` (all nullable or defaulted, so every old row stays valid;
`SCHEMA` and `_UPGRADES[6]` share the same constants, so they cannot drift apart), and adds the status מחזורי (in_progress,
recurring) at the end of the list if the name is free. A workspace that this version has upgraded is refused by an older
exe (the version check above). An `_UPGRADES` entry is a list of SQL strings or `(sql, params)` tuples, so names are bound parameters. `open_workspace` upgrades an older database in place through
`db.upgrade(conn, before)`: `BEGIN IMMEDIATE` first (a locked or write-protected file fails here, before anything is
copied), the version is read inside that lock (an instance that lost a race finds the work done), then `before(version)`
makes the copy `backups\old-v<old>-<time>.db` through a second connection (short name, because every file in `backups\`
must fit 260 characters when the folder is MAX_FOLDER_PATH long; outside the rotation of the 10 numbered backups, so it is
never deleted; an existing name is never reused, a `-2` is added), then all steps and `user_version` are written in the
same transaction (all or nothing). If the copy fails the workspace is not opened. `Workspace.upgrade_copy` is the copy's
path (None when nothing was upgraded); the launcher names it in a notice, because the settings list shows only the
numbered backups. The workbook is marked stale before the change. `check_workspace` accepts versions 1..USER_VERSION and
refuses newer ones, so an older program never opens an upgraded workspace. The copy runs on the GUI thread, once in the
life of a workspace (not measured on a large database or a network folder). Tests build their version-1 database from
`tests/frozen_schema_v1.sql`, a frozen copy of the old schema, and a version-2 database from that file plus
`_UPGRADES[2]`, and a version-3 one by adding `_UPGRADES[3]` (never by editing the current schema), so the next schema
change needs a version 8 entry in `_UPGRADES` and its own test, and nothing else (the version-6 database of a test is made
by `make_version_6`).

## 4. Repository API (`repo.py`)
`Repo(conn, on_change=None)`; every committed write calls `on_change()` (the context uses it to refresh the UI and to
flag the workbook stale). Writes use `with conn:` (commit/rollback). Validation problems raise
`UserError("<Hebrew message>")` (a plain Exception subclass defined in repo.py; never a raw sqlite3 error for
empty/duplicate names, bad dates, in-use items). Generic lookup tables are addressed by a whitelisted table name
(`LOOKUPS = ("subject","task_type","priority","status")`); the SQL builds
identifiers only from that tuple, values are always bound parameters.
```python
# settings
get_setting(key, default=None) -> str | None;  set_setting(key, value: str)
warn_days() -> int;  set_warn_days(n);  urgency_rules() -> list[str];  set_urgency_rules(list);  urgent_limit() -> int;  set_urgent_limit(n)
workspace_name() -> str;  set_workspace_name(name)
has_settings_password() -> bool;  settings_password_ok(password) -> bool;  set_settings_password(current, new)  # new "" removes it
# lookups (rows are dicts: id, name, sort, archived, + extras: status.kind, task_type.catalog)
list_items(table, include_archived=False) -> list[dict]
add_item(table, name, **extras) -> int;  update_item(table, item_id, **fields);  set_archived(table, item_id, flag: bool)
move_item(table, item_id, delta: int)            # -1 up / +1 down in the sort order
list_subtopics(subject_id=None, include_archived=False) -> list[dict];  add_subtopic(subject_id, name) -> int
update_subtopic(item_id, **fields);  set_subtopic_archived(item_id, flag);  move_subtopic(item_id, delta)
list_people(include_archived=False) -> list[dict]   # id, name, archived, issuer_rank
add_person(name) -> int;  update_person(item_id, name);  set_person_archived(item_id, flag)
set_issuer_rank(person_id, rank: int | None)     # 1..MAX_RANK (999), 1 = the most senior, ties allowed; None = no rank
person_task_order(person_id) -> list[int]        # task ids in the order this person saved for his personal report
set_person_task_order(person_id, task_ids);  reset_person_task_order(person_id)   # replace / forget it
type_steps(type_id) -> list[str];  set_type_steps(type_id, titles: list[str])   # replaces the default list (a step whose title stays is kept)
type_step_rows(type_id) -> list[dict]       # {"id","title","mode" auto|suggested,"folder_name","formats": [{"id","rel_path"}]}
set_type_step_rows(type_id, rows) -> list[int]   # saves IN PLACE: a row with the "id" of a step keeps it (and its formats)
add_step_format(type_step_id, rel_path) -> int;  remove_step_format(format_id)   # only the row: files are never deleted
usage_count(table, item_id) -> int               # tasks that reference it (UI warns before archiving or deleting);
                                                 # ValueError for a table that is not a list of tasks' values
project_type_ids() -> set[int]                   # task types whose catalog is engineering_project ("פתח תיקיית פרויקט")
# tasks
all_tasks(today: date, warn_days: int | None = None) -> list[logic.TaskRow]   # every task incl. archived, derived fields set
get_task(task_id) -> dict      # task columns (incl. "recurrence_every", "recurrence_unit") + "participants": [person ids]
                               # + "steps": [{"id","title","done","documents","kind","ref","type_step_id","due_date","done_date"}]
save_task(data: dict, participants: list[int], steps: list[dict]) -> int   # insert when data has no "id", else update
                               # steps: [{"id": int, "title": str, "done": bool, "documents": [path, ...], "kind":
                               # "step"|"folder", "ref": str, "due_date": ISO | None, "done_date": ISO | None}] in display
                               # order (a step with the "id" of one of the task's steps is changed in place and keeps its
                               # updates, any other is new, a step of the task that is not listed is deleted and its updates
                               # keep its title; the task's steps and their documents are replaced; "id", "documents",
                               # "kind", "ref" and the two dates may be left out; a folder is saved not done and without dates; an unknown kind raises
                               # ValueError and nothing is saved; see section 10a below)
set_task_done(task_id)                    # status := first non-archived status of kind 'done'; completed_date := today if empty
set_step_done(step_id, done: bool, day: date | str | None = None)   # ticking sets done_date (day, today when None) unless it has one; unticking clears it; a folder row is left as it is
advance_cycle(task_id) -> str             # "למחזור הבא": current_due += one cycle, returns the new ISO date
set_task_archived(task_id, flag: bool)
add_update(task_id, text, day=None, step_id=None) -> int   # a follow-up update of a task or of one of its steps (kind 'step' of THAT task); day None = today, a future day is fine; text stripped, 1..5000 characters
change_update(update_id, text, day, step_id)      # step_id None keeps the old title of an update of a removed step; a real step moves it
delete_update(update_id)                          # for good (the UI asks first)
task_updates(task_id) -> list[dict]               # newest day first, then newest entered; {id, task_id, step_id, step, step_removed, day, text, created_at}
delete_tasks(task_ids: list[int]) -> int   # deletes for good any tasks (archived or not; steps, documents, updates and participants go too);
                                           # one transaction; returns how many
delete_item(table, item_id, replacement_id=None) -> int   # deletes a list item (subject, subtopic, priority, task type, status, person)
                               # and returns how many tasks changed; see the rules below
ensure_deletable(table, item_id) -> None  # UserError when delete_item would refuse for a reason that needs no answer
duplicate_keys() -> rows (title, responsible's name, due date, archived) of EVERY task   # duplicate detection for the import
```
`save_task` rules (all enforced here, in one place): title required (trimmed); ids that are not None must exist;
dates are normalised with `logic.iso` and must be valid; `original_due := current_due` when original is empty and
current is set (editing the current deadline later never touches the original); `completed_date` is auto-filled with
today when the status kind is `done` and the date is empty, and cleared when the status kind is not `done`;
`created_at/updated_at` maintained; a participant equal to the responsible person is dropped; archived lookup items
may be kept on an existing task but cannot be newly chosen (`UserError`). Any task can be deleted for good (`delete_tasks`, from the tasks page: "מחיקה..." in the context menu of any
selection, or "ריקון הארכיון..." beside "הצג ארכיון"; both ask first, say that it cannot be undone and, for tasks that are not
archived, that the archive is the other way; the Delete key still only archives). No file or folder on the disk is ever deleted.
Lookup rules: names are trimmed, non-empty, unique (duplicate -> `UserError("שם זה כבר קיים")`); an item in use can be
archived (it stays on existing tasks); changing a status `kind` is allowed. Deleting a list item (`delete_item`, from the
settings lists: the trash button or "מחיקה..." in the context menu, after a question with "ביטול" as the default): the last
active status of a required kind (done, not started) cannot be deleted, as it cannot be archived (`ensure_deletable`); a status
that tasks use needs a replacement (`replacement_id`: another active status; the tasks
move to it, their completion date follows its kind) and the UI asks for it with `widgets.pick_one`; any other item that tasks
use is simply emptied on them (the task stays, the field becomes empty); deleting a subject deletes its subtopics (tasks
lose both) and a task type its default steps; deleting a person drops them from the participants of tasks and empties the issuer / enterer / responsible fields
they held. Everything is one transaction.

**Rank of the task giver and the order of a person's report** (schema 6: `person.issuer_rank`, `person_task_order`).
A person's rank is a whole number from 1 (the most senior) to 999; several people may share a rank; empty means no
rank, which sorts after every ranked giver. It is edited in the settings section "דרגות נותני משימה"
(`ui/settings_ranks.py`: a plain table of the active people with a small number box; leaving the box saves it, a rank of 0 is refused with a
message). `TaskRow.issuer_rank` is the rank of the task's issuer and `logic.issuer_rank_key(row)` the sort key (no rank = after all). The urgency criterion `issuer_rank` ("דרגת נותן המשימה") sits between the priority and
the dates; `logic.DEFAULT_URGENCY` (so every NEW workspace) is overdue, priority, issuer rank, days overdue, days left.
An existing workspace keeps the rules it stored, with one exception: rules that are still exactly the old defaults
(overdue, priority, days overdue, days left) get the rank at the same place, once, by the upgrade to version 6 (`db._UPGRADES[6]`);
a list the user changed is his, and the rules editor offers the criterion unchecked and the rank section says so. `person_task_order` keeps one position per task for a person; a task that is
not in it follows in the default order, and a closed task never comes back because of it (`report.ordered` only puts
in order the open tasks it is given); deleting a task for good or a person removes the rows.

## 5. `workspace.py`
```python
class Workspace:  folder, db_path, workbook_path, backup_dir, conn, repo, prefs (dict), name
    save_prefs(); mark_workbook_stale(); close()   # close(): backup if data changed in this session, close conn
create_workspace(parent_dir: str, name: str) -> Workspace    # creates <parent_dir>/<name>; refuses an existing non-empty
                                                             # folder; invalid Windows file-name characters -> UserError
check_workspace(folder: str) -> None                         # ALL validation (folder exists and is readable, workspace.db present,
                                                             # SQLite header, application_id, user_version <= USER_VERSION, quick_check on a
                                                             # short-lived connection); raises UserError(Hebrew). Thread-safe: the
                                                             # launcher calls it in a worker thread before opening
open_workspace(folder: str) -> Workspace                     # check_workspace + connect (GUI thread); never creates a database;
                                                             # an older database is copied and upgraded first (ws.upgraded)
backup_now(ws) -> Path ; list_backups(ws) -> list[Path]
read_backup(path) -> BackupInfo(path, name, tasks, archived, version, modified)   # restore, step 1 (worker thread): looks into a
                                                             # backup through db.connect_readonly (writes nothing, leaves no side file);
                                                             # Hebrew UserError for a missing, foreign, newer or damaged file
restore_backup(backup, checked) -> None                      # restore, step 2 (worker thread): a COPY of the backup (SQLite backup API from a
                                                             # read-only connection) into `workspace.db.creating` of the folder from
                                                             # check_new_workspace, checked against the backup, then renamed to workspace.db;
                                                             # a failure removes only what this call made
open_restored(checked) -> Workspace                          # restore, step 3 (GUI thread): open_workspace of the new folder (an older schema
                                                             # is upgraded, with the usual copy in the NEW backups folder)
path_warnings(path: str) -> list[str]   # Hebrew, lexical only (no I/O): UNC/network share, mapped network drive
                                        # (GetDriveTypeW), OneDrive/Dropbox/Google Drive/iCloud folder names
safe_start_dir(preferred: str | None) -> str   # local folder to start file dialogs in (user profile if unsure)
recents: load_recents() -> list[dict{name,path,last_opened}];  add_recent(name, path);  remove_recent(path);  clear_recents()
```
**Recents are inert strings.** Loading/adding/removing/clearing recents and drawing the launcher must never stat,
resolve, open, enumerate or list any remembered path (no `os.path.exists`, `Path.exists/resolve/is_dir`,
`QFileInfo`, `QDir`, `QCompleter`, `QFileSystemModel`, `QFileIconProvider`); they are shown as text with the status
"לא נבדק". Only an explicit click on a recent entry (or Open/Create) touches the filesystem, and then validation
(`path_warnings` first, then existence/header checks) runs in a **worker thread** so a dead network drive cannot
freeze the window; the GUI thread then opens the connection. File dialogs always receive an explicit
`safe_start_dir`. Remembered paths are never scanned. The only scans are `folders.scan` of the one folder the user has
just chosen as the existing folder of a task, the listing of the formats library (`folders._formats`) and the probe, all in
worker threads on an explicit action (section 10); folders linked to tasks/projects are opened only on an explicit
click, in a worker thread; the existence check happens there and a missing/denied folder gives a Hebrew message.
Network/sync paths: warn with a confirmation (default = cancel); never silently proceed.

## 6. Excel (`excel.py` + `ui/excel_ui.py`)
- Real XLSX through openpyxl: right-to-left sheets, Hebrew sheet names and headers (header row bold + shaded,
  frozen, autofilter, sensible widths), real date cells formatted dd/mm/yyyy, text cells forced to strings (a value
  starting with `= + - @` must never become a formula). Writes go to `<file>.partial` then `os.replace`; a
  `PermissionError` (file open in Excel) becomes `WorkbookLocked`; the database is never rolled back for it, the
  user is told the workbook needs refreshing and `workspace.json` keeps `stale: true`.
- Workbook sheets: **משימות** (all tasks of the workspace, archived marked) and **סיכום** (counts by status and
  deadline state). "Refresh workbook" is explicit. Before overwriting, compare the file's size+mtime signature with
  the one stored after our last write; if it changed externally, ask: import the changes first / overwrite / cancel
  (default cancel). Never overwrite silently.
- Export all / export filtered write the same task columns to a file the user picks; "ייצוא ל־Excel..." in the
  context menu of the task table writes the selected tasks (archived ones too) to a file, to share them.
- Import (tasks list): choose file and sheet -> column mapping (headers auto-matched by their Hebrew names, editable)
  -> **preview with per-row validation** (title required, dates parse, lookup names resolve) and **duplicate
  detection** (same normalised title + same responsible + same current due date as an existing task, or repeated in
  the file) -> summary of what will be created (new people/types/subjects are created from names
  after approval; an unknown *status* or *priority* name makes the row invalid) -> explicit approval -> one
  transaction. Duplicates default to "skip" with an explicit "import anyway" choice. Never updates or overwrites
  existing tasks.
- There is no project import and no project template any more (P1; the project list is gone). The launcher has no import
  button either: the owner dropped the spec's launcher item "ייבוא פרויקט" (2026-12-10).
- Task-list template (`excel.write_tasks_template`, menu "ייבוא" > "הורדת תבנית לרשימת משימות…" and the
  "הוספת משימה" menu): sheet **הוראות** (Hebrew instructions: the status and priority names of the workspace, what is
  created automatically, what an error row and a duplicate mean, every column) and sheet **משימות** with only the header
  row, one column per field of `IMPORT_FIELDS` in this order: שם המשימה (the only mandatory one), תיאור, סוג משימה, נושא,
  תת־נושא, נותן המשימה, מזין המשימה, אחראי משימה, משתתפים נוספים, תאריך התחלה, מועד יעד מקורי, מועד יעד (תג"ב), תאריך
  השלמה, עדיפות, סטטוס, שלבי ביצוע, תיקייה (`logic.DUE_LABEL` is the one name of the due date everywhere). A header of an
  older file is still read: "מועד יעד נוכחי" is mapped by `excel._OLD_HEADERS`, and the columns פרויקט, תאריך קבלה and
  הערות of an older file match nothing and are ignored (the template's instructions say so). The import wizard selects the sheet "משימות" when the
  workbook has one. The "הוספת משימה" button (header and tasks page) opens a menu: "משימה חדשה", "העלאת רשימת משימות
  מקובץ Excel…" (the import above), "הורדת תבנית לרשימת משימות…"; Ctrl+N still opens the dialog directly. The tasks page
  fills its menu on first use so that importing the page still does not load openpyxl.
- Personal report (menu "ייצוא" > "דוח משימות לאדם...", `report.py` + `ui/person_report.py`): the open (not done, not
  cancelled, not archived) tasks of one person, as the responsible person or an additional participant (not merely as
  the issuer). Default order: due date (a task with no date last), then the priority list order, then the issuer's rank,
  then the id; a saved order (dragging a row, the right-click menu or Alt+Up / Alt+Down, then "שמירת הסדר") comes first
  and new tasks follow it; "ברירת מחדל" asks, then forgets the saved order. The sheet **דוח משימות** (right-to-left,
  header row 4 under the person's name and the date) has the columns מס', משימה, סוג משימה, עדיפות, סטטוס, מועד יעד
  (תג"ב) (a real date), נותן המשימה, אחראי, התקדמות (steps done/total); it is written in a worker thread from the order
  on the screen, saved or not. No Word output yet.
- Read workbooks with `read_only=True, data_only=True`; parse in a worker thread; commit on the GUI thread.
- The steps column of an export lists the steps only (✓ before a done one): catalog folders and catalog entries are not
  exported, so an imported task has typed steps without a "?" explanation.

## 6a. Outlook drafts (`mailing.py` + `ui/mail_ui.py`) and restore from a backup
- "שמירת טיוטה ל־Outlook..." (context menu of the task table; `mail_ui.send_tasks_dialog(ctx, parent, rows)`, and
  `send_today_dialog(ctx, parent, due, fillers, day)` for the list of today) asks where to save (`widgets.pick_save_file`,
  proposing `<title>.eml`) and writes a draft as an RFC 5322 `.eml` file with `X-Unsent: 1` and an empty `To:` there, in a
  worker thread, through `<file>.partial` renamed over the target (the save dialog already asked about replacing it). **The
  program never opens the file** (the owner's decision of 2026-12-14, version 1.1.2; 1.1.0 and 1.1.1 wrote it into the temp
  folder and opened it with `QDesktopServices.openUrl`, which no longer exists in the code): a box says where it is and that
  nothing was sent or opened, with "פתיחת התיקייה" (`widgets.open_folder_in_explorer`, which shows the folder that holds a
  file) and "סגירה"; the user opens the file himself, which normally shows it in Outlook as a draft to complete and send. No
  COM, no `mailto:`, no network or process code: `mailing.py` is plain functions that write the
  bytes by hand (UTF-8 subject as RFC 2047 encoded words of at most 75 characters, `multipart/mixed` holding
  `multipart/alternative` (plain text + HTML with `dir="rtl"`) and the Excel attachment, all base64, CRLF line ends).
  The attachment is the same workbook as "ייצוא ל־Excel...", built in memory (`excel.tasks_workbook_bytes`). The program
  never deletes a draft (the user chose where it is). The format was checked with a strict parser of our own and with the
  standard library `email` package in the tests; **opening the draft in a real Outlook was NOT verified** (none was
  available), so check it on a PC that has Outlook.
- Restore from a backup (launcher tile "שחזור מגיבוי..." -> `launcher.RestoreDialog`): pick a `.db` backup (the dialog
  starts in the `backups` folder of the last workspace, computed from the remembered text only after the click), the
  dialog shows the name, the number of tasks, the file date and the schema version when it is older; then the parent
  folder and the name of a NEW workspace (the same checks and warnings as creation). The backup and the workspace it came
  from are never changed. The new workspace is named what the user chose (`workspace_name` is the only value changed in
  the copy), it has no Excel workbook until "רענון חוברת העבודה". `db.connect_readonly` / `db.is_intact(path,
  readonly=True)` are the read-only way into a file that is not ours to modify.

## 7. UI rules
- Two themes, light (the default, the spec's "initial default") and dark grey, chosen with the sidebar button
  (the launcher has the same button) and remembered in `app_settings.json` (`"theme"`). Fusion style + one QSS
  template in `ui/app.py`. Tokens: spacing 4/8/12/16, radius 6, body font 10-11 pt (Segoe UI; it has Hebrew), indigo
  accent, deadline colours green/orange/red/grey always with a text label. Design for 1366x768 (minimum window
  1100x680) and 1920x1080.
  Colours live in `app.LIGHT` / `app.DARK` (+ the deadline triples); `set_theme` changes `COLORS` and
  `DEADLINE_COLORS` IN PLACE and clears the icon cache, `apply_theme` also sets the palette, the stylesheet and the
  window-frame scheme (Qt 6.8 dark title bars). A colour copied into a variable or stylesheet at IMPORT time would
  stay old: build such things in a function (`dashboard.CARDS` holds colour functions, `_urgent_qss()`,
  `main_window._nav_style()`, `excel_ui._row_color()`). A stylesheet cannot recolour an SVG, so the dark theme has its
  own arrows, chevrons and check mark in `resources/theme`. `MainWindow.build()` builds the sidebar, header and pages;
  a theme switch calls it again on the same window (page, filters and data live in the context and survive; sort
  order, the collapsed filter panel and the chart's back history do not). The launcher only redraws its icons.
  Tests must not leak a theme: `tests/ui/conftest.py` resets it after every test, and `configure_application`
  takes the theme as an argument (only `main.py` reads the settings file) so the tests never read the real one.
- RTL: `app.setLayoutDirection(Qt.RightToLeft)`, locale he_IL; sidebar on the right; forms right-aligned; table
  headers right-aligned; Hebrew text never reversed by hand. Paths, file names, ids and e-mail like values are shown
  left-to-right through `widgets.ltr()` / `LtrLabel` / `LtrLineEdit` (display only - never store the characters that
  `ltr()` adds). A path inside a list row or a tooltip (the documents of a step) goes through `widgets.path_text()`
  instead, which wraps it as `ltr()` does and puts a left-to-right mark after every backslash, so that Hebrew folder
  names keep their order from the drive to the file in a left-to-right list and in a right-to-left tooltip (both
  measured by a test); the row carries the exact path in its data. An icon that must stay coloured when its row is
  selected gets its own `QIcon.Mode.Selected` pixmap (copy the cached `icon()` first: it is one shared object).
- No character that Segoe UI lacks in any text of the program: `ltr()` is a left-to-right embedding (U+202A ... U+202C)
  padded with right-to-left marks (U+200F), never the isolate characters U+2066-U+2069, and menu buttons end with
  `widgets.MENU_MARK` (U+25BC), never U+25BE. The first text layout of a glyph that Segoe UI does not have (U+25BE, U+2060,
  U+2066-U+2069) makes Windows search every installed font, once per process, at the first window: about 0.5 s and 57 MB of
  working set (1.2 to 2 s with a CPU throttled to emulate an old PC; a real old PC was never available, and the offscreen
  platform of the tests does not show it).
  Replacing only the triangle just moved the stall to the first dated task row, whose days-left cell was wrapped in
  isolates, so all of them had to go together, and `tests/ui/test_glyphs.py` fails when a string of `manager_ist/` holds
  one (outside a regex that strips them) or any other symbol that Segoe UI lacks (it asks `QRawFont.supportsCharacter`:
  `QFontMetrics.inFontUcs4` counts the fallback fonts and wrongly says yes). `probe.py` keeps its own isolates, so the
  report of the launcher's shared-folder probe pays the search once when it is first shown (0.5 to 0.8 s), and so does
  a user's own emoji or Chinese text the first time a task title holds one (about 0.7 s): that cannot be avoided. U+25BC was
  chosen by rendering the header and the tasks toolbar (U+02C5 reads as a Latin "v"; U+25BC is heavier than the old
  triangle but reads as a menu mark, and the header still fits at the minimum width; the three buttons are 14 px wider
  together, so the long name of the demo workspace is cut two letters earlier at 1100 px). The padding with U+200F is
  needed: after a bare embedding a number is taken for part of the run before it and lands on the wrong side (6 of 34
  painted samples differed from the isolates); with the marks the painted text was pixel-identical to the isolates in 34
  of 34 sentences that start with Hebrew, and so were the dashboard, tasks and settings pages and the task dialogs
  (revised due date, document rows) rendered with both: 19 of 19 screens, light and dark, 1100 and 1366 px. A sentence
  that starts with a Latin word is the exception: the donut tooltip of a slice under 0.05% ("Alpha: ... (<0.1%)") broke
  its parentheses, so `donut.percent_text` uses a left-to-right mark there and a test pins it.
  Known differences from an isolate: (1) a control inside the text could leave the run open or close it early and
  scramble the rest of the message, so `ltr()` and `folders._ltr()` drop U+202A-U+202E and U+2066-U+2069 from their
  text (wrap a text once: the wrapper of an already wrapped text loses its embedding); (2) Qt takes the direction of a
  label, message box or tooltip from its first strong letter, and skips an isolate there (a plain text) or does not (a
  rich text) but never skips an embedding: the leading U+200F keeps a text that starts with a path right to left, and a
  label or tooltip that holds nothing but a wrapped text (a lone path, number or name), like a rich text that starts
  with one, is now right to left and right-aligned (it was left to right; measured on the Windows platform): set the
  alignment explicitly, as pitfall 2 says, when the edge matters; in a message box (and any rich text) every line that
  starts with a wrapped run is now a right-to-left paragraph, not only a lone path: a path on its own line that is
  shorter than the box moves from the left edge to the right edge, a long path that wraps keeps its break points but its
  ragged edge changes side, and a bullet line that starts with a Latin name is mirrored ("• Docs: error" reads
  "error :Docs •"). That is the usual layout of a Hebrew dialog and Hebrew-first lines are identical, but it is a visible
  change and the three folder-result boxes of the task dialog (found, not created, format files not copied) were never
  looked at by a person; table and list cells take the direction of the widget, not of their text, so they did not
  change; (3) the wrapper is four characters, not two (`path_text(x)[2:-2]` is the path with its marks); (4) the
  wrapper is not idempotent: wrapping a wrapped text changes how it paints, and nothing calls `ltr` on a text twice.
- Qt pitfalls we already paid for: (1) `QDateEdit` shows `yyyy/MM/dd` under RTL -> force the field LeftToRight
  *before* `setDisplayFormat("dd/MM/yyyy")`; (2) digit-only or Latin-only QLabel text jumps to the wrong edge in RTL
  -> set alignment explicitly; (3) never call `QTableView.selectRow`/`selectColumn` in RTL (blank selection) -> use
  `setCurrentCell`/`selectionModel().select(index, Rows)` with a valid index; (4) a custom `QTranslator.translate`
  must return `None`, never `""`, for "not found"; (5) Qt objects are created and destroyed on the GUI thread only -
  worker threads receive plain data and return plain data, never touch Qt objects or the sqlite connection;
  (6) every `QFileDialog` call gets an explicit safe start directory and uses the native dialog; (7) tests must patch
  `widgets.say/ask/error/pick_*` - a real modal box hangs the test run forever; always use a shell `timeout`;
  (8) the columns of a rich-text `<table>` are NOT mirrored in a right-to-left QTextBrowser or tooltip (measured): write
  the cells in the order they must appear from left to right;
  (9) `stage_picker.choose` opens a modal dialog (it returns the entries the task is to have, or None when cancelled):
  the UI tests replace it (`picker` fixture in `tests/ui/conftest.py`); (10) a QLabel whose text holds only digits and
  neutral marks lays out left to right: start it with U+200F (the progress "· 3/5" after the steps heading);
  (11) a window that is disabled while a worker runs still receives the title bar's X, so `widgets.run_and_wait` installs an
  event filter that ignores Close until the worker is done; (12) with the program's style sheet, Qt draws the tick of a
  right-to-left checkable table cell over the first characters of its text: the preview table of `folders_dialog.py` sets its
  own item padding (and `NoSelection`, which also removes the stray focus box).
- Qt standard strings (context menus, standard buttons) come from `resources/qt_translations/qtbase_he.qm` plus a
  small gap translator (copy the idea from the legacy `i18n/qt_gaps.py`); our own dialogs use explicit Hebrew
  button texts.
- Icons: the Tabler SVG subset in `resources/icons` (MIT, license in `packaging/licenses`). Delete unused icons at the
  end. Tint them for the theme; flip direction-dependent ones for RTL.
- **Windows (user requirement):** every top-level window and every dialog (launcher, main window, task dialog, import
  wizard, create-workspace dialog, ...) has the standard title-bar buttons minimize, maximize/restore and close, and is
  freely resizable: use normal window decorations (never `FramelessWindowHint`), set the flags
  `Qt.Window | Qt.WindowTitleHint | Qt.WindowSystemMenuHint | Qt.WindowMinMaxButtonsHint | Qt.WindowCloseButtonHint`
  on every `QDialog` (a plain QDialog has no minimize/maximize), never call `setFixedSize`/`setMaximumSize`, give each
  window a sensible `minimumSize`, and let layouts stretch so content scales from 1100x680 up to maximized 1920x1080
  (and beyond). Only the small Qt message boxes and the native file dialogs are left as they are.
- Every screen needs a quick screenshot review (render with the real theme at 1100x700 and 1366x768, open the PNG,
  look for clipping, wrong alignment, English leftovers, low contrast).
- **The task form (P1, the owner's order).** `task_dialog.py` builds the form from small methods (`_create_fields`,
  `_create_folder_controls`, `_create_people_controls`, then `_essentials`, `_description_tab`, `_people_tab`, `_dates_tab`,
  `_steps_column`, `_save_buttons`; a field is placed with `_field(grid, row, column, key)`, a caption and widget with `_pair`):
  name, type, subject, subtopic, responsible, due date (`logic.DUE_LABEL`, `מועד יעד (תג"ב)`), priority, status and folder are
  always visible; the tabs hold the description, the people (issuer, enterer and additional participants, each with a "+") and
  the dates. `REQUIRED` lists the fields marked "*": only the dialog refuses a save without them (`_missing_required`, which
  names them and focuses the first), not `Repo.save_task`, so the Excel import is unaffected. Notes, project and received
  date are not in the dialog and not in the repository's writable column lists, so an edit never erases them. The
  folder button reads `widgets.PROJECT_FOLDER_TEXT` ("פתח תיקיית פרויקט") for a task whose type has the catalog
  `engineering_project` (the tasks page asks `Repo.project_type_ids`) and "פתיחה" otherwise;
  `widgets.open_folder_in_explorer` tells "no permission", "not found" and "the drive or server is not available" apart
  (`widgets._failure_kind` reads the Win32 error number through `winfile.classify`, loaded only when a failure needs it)
  and never raises. Tests that save a task from the dialog with only a title opt out of the rule through the autouse
  fixture `only_the_title_is_required` in `tests/ui/conftest.py` (`REQUIRED = ("title",)`); a test of the rule itself asks for
  the fixture `all_required`.
- **Involved-person filter (P1).** `logic.TaskRow.participant_ids` (filled by `Repo.all_tasks` with one query) and
  `logic.Filters.involved_id` ("אחראי או משתתף"): a task matches when the person is its responsible one or one of its additional
  participants. It is a normal filter: on the tasks page and the dashboard, counted by `Filters.active_count`, cleared by the
  reset button, and the donut groupings (`logic.GROUPINGS`, now eight: the project grouping is gone) do not change.
- **Deleting in the lists (P1).** The settings lists have a trash button (icon only: a text button made the page wider than the
  minimum window) and "מחיקה..." in the context menu; a status that tasks use asks which status to move them to (a combo box
  made by `widgets.pick_one(parent, title, label, items, ok) -> int | None`). Every deletion asks first and the default is
  "ביטול"; the text says how many tasks are affected and that the archive is the gentler way.

## 8. Quality bar for every module
Tests for the happy path and for each refusal path, written with the module; no test depends on another module that
does not exist yet; `uv run ruff check .` clean; no dead code, no TODOs, no commented-out code; docstring on every
public function that says what it guarantees (not how). Reuse `logic.py`; do not re-implement its rules.
Legacy code (git tag `legacy-v1`, also extracted to `C:\Users\yarde\OneDrive\Desktop\TheTaskManager_legacy_v1`) may be
*read* for ideas (RTL date edit, theme QSS, qt gap translator, PyInstaller spec); copy only what is small and needed
and re-check it against these rules. Do not import from it.

## 9. Shared-folder probe (stage 1.0 of the next phase, `docs/PHASE2_PLAN.md`)
Not part of Phase 1; sections 0-8 above are unchanged. The probe finds out, before any shared-board code is written, what
the organisation's file server really does, and writes a Hebrew report for IT (hand-over text: `docs/PROBE_FOR_IT.md`). It
changes no workspace data, adds no dependency, remembers no path and keeps no settings (no recents entry, no settings file).
It writes only its small test files, where the user points it, and the report: to the file the user chooses (the dialog's
save button, `--out`) or, for a console-less `--probe` run without `--out`, to `%LOCALAPPDATA%\Manager-ist\probe-report-<stamp>.txt`.
It touches the file system only when the user runs it, never at start-up.

**`winfile.py` (ctypes, worker threads only).** Any call can block for about a minute on a dead server, so none runs on the
GUI thread and none touches Qt objects or the sqlite connection. Python's `open()` drops the Win32 error, so files are opened
with `CreateFileW` and a failure is an `OSError` that keeps the code. A failure is classified by that code, never by the
Python exception class (error 53 or 67 arrives as `FileNotFoundError`, exactly like a missing file), into denied, credentials,
missing, unavailable, in use, full (no space or quota used up), timeout (our own limit) or unknown (the default for a code in no
list); the Hebrew sentence of each kind is in `probe.py`. The layer also holds: the write dry run (open the target FOLDER with
FILE_ADD_FILE and `FILE_FLAG_BACKUP_SEMANTICS`, no side effect; it matched a real create on local NTFS with emulated users, not
yet on a real share), the owner SID of a file, `WNetGetUniversalNameW` (mapped drive to UNC; `canonical_path` also accepts the
`\\?\` forms), `NetShareGetInfo` level 1005 (share flags: Offline Files mode, DFS, access-based enumeration: an RPC to the
server's Server service over IPC$, not a file call), `IsUserAnAdmin` (it sees an elevated administrator only), and a per-step
time limit (`attempt`): a call stuck in synchronous file I/O is cancelled with `CancelSynchronousIo` (shown on a blocked local
read, not on a hung server connection), any other call (share information, name lookups) is abandoned in its daemon helper
thread. Reads of shared files use share mode read|write|delete so the probe never keeps another PC from deleting or renaming.
All of it is Windows API calls: SMB is done by Windows, the program opens no socket, and the self-test check that no network
module is loaded stays.

**`probe.py` (no Qt).** `run(folder, scratch, suites, *, role, seconds, recheck, progress, cancel) -> str` returns the whole report
text. It runs in a worker thread, calls `progress` with one short Hebrew line per step, and stops between steps when the
`cancel` event is set. Computer and user names come from the environment variables (`platform.node()` would open a socket).
Every call goes through `winfile.attempt`, so a dead server costs a time limit and not a frozen run. Every check is עבר, נכשל,
נבדק חלקית or לא נבדק (plus information lines). The report opens with a summary line and a decision section (the go / no-go
matrix of this one run: the verdict itself is human, drawn from the reports of all the accounts), then one section per suite
and "מה לא נבדק". Its thresholds (repeated listing of 2,000 names 1 s, 200 files with 8 threads 10 s, p95 one-way visibility 30 s)
are proposals to be confirmed with IT. A stop is reported as a stop and never as a timeout, a lost round or a pass: one marker
line under the summary, the header lists only the suites that started, the others go under "מה לא נבדק". A result that could not
be measured is לא נבדק, and a scratch folder on a local drive is marked as not measuring a server. The four suites and what each
writes:
- Suite 1 (the board-like folder): identity, canonical UNC path, listing, the dry run against a real create (`_probe` is made first
  when missing, and removed again if the dry run then refuses), create under the final name + write + flush + close +
  byte-exact read-back (also without the file cache), then attempts to re-open the file for write, append, delete, permission
  or owner change, a rename (put back when it works), a same-name create and, only when everything else was refused, a real
  delete of a spare file. All refused (error 5) is hardened, any success is not hardened, anything else is undecided; an
  elevated administrator gets "not decided", and an account whose folder ACL grants Full control (a member of the board-admins
  group, the backup account, the server's Administrators if added back; local elevation does not matter against a server;
  reasoning, not yet measured against a real server) is NOT detected, so such an account fails the check by design and editor
  accounts must be used. Then the owner SID, a
  half-written file and a retry under a new name, a new sub-folder, the share flags, and read-only looks at `log\` when it
  exists (the owners of up to 20 files). A folder path that would reach 248 characters (the longest folder of the run, `.shard`; a file may reach 259) stops with its own
  message before anything is made, because Windows then reports "not found" (code 3 or 206) when long paths are off; a share of this
  very PC (`\\localhost`, `\\127.x.x.x`, its own name) counts as a local drive. It
  writes under `_probe\<computer>-<user>\` (into `_probe` itself when that sub-folder cannot be made), per run
  `probe-<stamp>-<4 hex>` with the suffixes `.csv` (the real create), `.att0` (the torn file), `.att1` (the retry), `.del` (the
  spare file; it stays on a hardened folder, where its delete is refused) and `.shard` (an empty folder, a new name every
  run). The clean-up removes what the run made, newest first; on a hardened folder the files stay and the INFO row
  "קבצי בדיקה שנשארו" counts them. What the dry run refuses is never attempted, and a viewer's run creates nothing. A failed sub-folder or retry makes the decision row PARTIAL (checked before the hardening).
- Suite 2 (scratch folder): 2,000 files of about 450 bytes created and timed, then deleted; listings of 500 and 2,000 names
  (the first and a repeated one); 200 files read with 1 and with 8 threads. A listing that fails or comes back short is a
  FAIL, not a measurement.
- Suite 3 (scratch folder `pingpong`, two PCs, `role` "start" and "answer"): a ping-pong of new files and folders, 20 rounds of
  each. Each round trip is timed on the starter's own clock only (no clock is compared between PCs); the report gives p50,
  p95 and max of half the round trip. The starter waits up to 10 minutes for the answerer and 2 minutes per round; a round
  without an answer is a FAIL (in the suite and in the decision) and p95 is reported only when all 40 rounds were answered.
  The answerer waits up to 30 minutes for a start file (one whose `done-` file exists is a finished session and is skipped),
  follows a new one when its own is gone, and treats a name its own PC already wrote (a restarted answerer) as written. A
  write of the starter or the answerer that fails is a FAIL of that PC with its Win32 code, never "the other PC did not answer"
  (only the answerer's last file, `bye-`, which just lets the starter finish early, is not reported). The answerer's PASS needs
  at least one answered message. After a stop the starter only cleans up: the answerer does not notice it, keeps waiting (an
  hour from its own start at most, then it ends with PARTIAL) and has to be stopped by hand. Both remove only names of
  this suite's own pattern (`go-`, `ready-`, `done-`, `bye-` and `a-`, `b-` with a session of 6 hex digits): one pair of PCs per
  scratch folder.
- Suite 4 (scratch folder): one small flushed file per second for `seconds` seconds (the loop also ends when that much time
  has passed, counting the extra time blocked calls took beyond their second), so a cable can be pulled; every error is logged with its Win32 code and block
  time; afterwards the folder is listed (for up to three minutes while the network is still down) and again after each
  `recheck` delay (default 60 s) to see whether a stalled write completes late. A confirmed file that is missing is a FAIL.
  PASS only when the drill was observed (a write failed with a network error, "server unavailable" or our own time limit, or
  one call blocked for at least 5 seconds; a denial, a full disk or a file in use does not count), the loop ran to its end and
  something was confirmed; otherwise PARTIAL with "התנהגות בניתוק לא נבדקה" (the row also shows the longest block).

**Entry points.** `ui/probe_dialog.py` (launcher tile "בדיקת תיקייה משותפת") runs `probe.run` in a worker thread (no Qt object
in the worker, section 7; it passes no `recheck`, so the default 60 s applies), shows the progress lines, and lets the user
save or copy the report. Before suites 2 to 4 it asks for confirmation; "עצירה" keeps the report of what was done; closing the
dialog during a run asks first ("עצירה וסגירה" / "המשך הבדיקה") and Yes stops the run and drops its report.
`Manager-ist.exe --probe <folder> [--scratch <folder>] [--suites 1,2,3,4] [--role start|answer] [--seconds N]
[--recheck 60,600] [--out <file>]` (also `--probe=<folder>`) runs the same suites without a window. `--probe` is required in
every run, `--scratch` for suites 2-4; defaults: suites 1, role start, `--seconds` 120 (at least 1), `--recheck` 60 (delays in
seconds, comma-separated; empty means none). The arguments and `--out` (opened in append mode) are checked before anything
runs; a usage error is a Hebrew sentence on stderr with exit code 2. The report goes to stdout and then to the `--out` file
(UTF-8 with BOM); stdout and stderr are switched to UTF-8. The exe is windowed (`console=False`), so it prints nothing, shows
no progress and returns to the prompt at once: use `start /wait "" Manager-ist.exe --probe ... --out <file>` and read
`%ERRORLEVEL%`: 0 no check failed, 1 a check FAILed (the expected "board not hardened" of a plain Modify folder, a viewer, an
account with Full control on the folder), 2 a usage error, 3 the report could not be written to `--out`. Ctrl+C in a
console run (from source) asks the run to stop like the dialog's stop button: it acts after the current long step (the
2,000-file creation block, a recheck wait), then the clean-up and the report. Without a console and without `--out` the report is saved under
`%LOCALAPPDATA%\Manager-ist`.
Status: implemented, not yet run against a real file server.


## 10. The folders of a task (`folders.py`, `formats.py`, `ui/folders_dialog.py`)
Requested by the owner on 2026-12-12 (outside the staged order of `docs/PHASE2_PLAN.md`; it is a part of stage 2.3
without that stage's checklist, per-type templates or alternative destinations).

**What the user sees.** In the task dialog the field "תיקיית המשימה" has one button "בחירה ▼": "בחירת תיקייה קיימת…" and
"תיקייה חדשה בשם המשימה…" (choosing a document is gone). Beside it the box "יצירת תיקיות למשימה ולשלבים" (off in every
task). When it is ticked and the task is saved, the program shows a preview (`FoldersDialog`), and only "יצירה ושמירה"
makes the project and step folders (the formats library is made once when the first preview is prepared, so the preview can
list the ready formats; when it cannot be made the preview says so in one visible line and only the explanation files are made);
"שמירה בלי ליצור תיקיות" saves the task alone and "חזרה לעריכה" returns to the form. A project folder whose own parent folders do
not exist is created with them, and the preview says so and counts them. The project folder
is the one in the field, or (empty field) one asked for with the folder picker: the new folder is `<picked>\<task name>`.
Every step of the task gets a numbered folder in it, e.g. `04_מפרט ותוכנית עבודה`, linked to the step as its folder
afterwards. A step typed by hand gets a numbered folder too (without an explanation file); a type without a guide gets the
folders only. Choosing an EXISTING folder reads its numbered sub-folders (`scan`) and offers to link them to the steps
(`adopt`; a folder with no step may add one); nothing on disk changes and there is no in-app file listing (a double click on
a linked folder opens Explorer).

**Names (`folders.py`, no Qt, no sqlite).** `number_steps`: a step chosen from a guide keeps the code of its entry (the
guide's 01-12 and 00, 13-16), a step typed by hand gets the smallest unused number that is at least its position;
`step_folder_name` is `<number>_<title without its own number>` made safe for Windows (`logic.safe_folder_name`, 60 letters).
`plan(project, steps, type_name, library)` returns the items (the project folder first, index -1); its only disk access is
one stat of each linked path (it runs in the worker of `_inspect`). A step that is already linked to a numbered folder directly
inside the project folder (one of its documents: when the path exists the disk decides, a folder of any name counts and a file
does not; a path that is not there is taken for a file only when it ends like one, `03_RFI.docx`) keeps that folder whatever
it was renamed or renumbered since, so a second set is never made; the number of such a folder is reserved, so a hand-typed
step never gets it. `scan` and the linking only take `<1-3 digits><separator><name>` folders: a date or a decimal ("12.03.2024
ישיבה", "1.2 כללי") is not a step folder (an underscore date, "12_03_2024 ישיבה", still is: the program's own names put an
underscore right after the number). `look(items)` reads what is there (read-only) and gives each item a `Look(state, adds,
detail, parents)`: the state is new / exists / a file in the way / path too long (the folder over 230 characters, or a file to
be put in it over 259, counted in UTF-16 units as Windows does) / cannot be checked (this includes a drive or share that is
not there); `adds` are the files `create` would add; `parents` (project item only) is how many missing folders above the
project folder are made too. `create(items, chosen)` makes the chosen folders and returns an
`Outcome(index, path, ready, refused, error)` per item, never raising `OSError` (`ready`: the folder is there, so the step is
linked even when a file in it failed; `refused`: library files over the limits, which the dialog tells about without treating
them as an error; `error`: the Hebrew message); when the project folder itself fails it stops and returns only that
failed Outcome. Every path, file name and system text inside these Hebrew messages is wrapped as a left-to-right run by `folders.py`
itself (a private `_ltr` that repeats `widgets.ltr`: a test keeps them equal; `probe.py` has its own, with isolates), so the dialogs show them as they are. Rules: a folder that exists is reused; a file is created with
exclusive-create mode and a file that exists is never replaced, so a second run adds only what is missing; the only thing
ever removed is the half-written copy that the same call created and could not finish; the program never deletes, renames or
overwrites. A step folder is made with `os.mkdir`, so it never makes its parent. The explanation file (`הסבר על השלב.txt`, or
`הסבר על התיקייה.txt` for the cross-cutting folders) is written from the catalog (what to do, the documents with their short
names, when to move on, the guide's notes), UTF-8 with BOM and CRLF, every line starting with U+200F so that Notepad shows it
right-to-left.

**Formats (`formats.py`).** The library is the folder `פורמטים` next to `workspace.db`: `<library>\<task type>\<folder name of
the guide entry>\files`. `ensure_library` makes it (with `הסבר על הפורמטים.txt` and one starter `.docx` per document of the
guide that has an abbreviation, named like `תכולת עבודה (SOW).docx`) only when the folder is absent: a library that exists,
even an empty one or one whose files were deleted, is never touched. The starter files are general placeholders (a title,
"מטרת המסמך", a few lines, a signature line), not the organisation's real forms: the owner replaces or adds files. The library is
built in a unique sibling folder, made with one plain `os.mkdir` (`פורמטים.tmp-<pid>-<hex>`), and published with one rename, so a
failure half-way leaves no library and any `OSError` is raised at once (never `tempfile.mkdtemp`: on Windows it retries a
`PermissionError` practically forever, which locked the window, and it gives the folder an owner-only ACL without inheritance;
a killed program can leave a `פורמטים.tmp-…` folder, which is harmless). The guide's stages read the folder of their guide entry under
the type folder of their own guide ("ניהול פרויקט", even when the task type was renamed; a library made by the build
that called the type "פרויקט הנדסי" must have that folder renamed by hand, the program never renames a user's folder); a step typed by hand reads
`<library>\<task type>\<its title without the number>`. `folders.py` copies the regular files of that folder into the step
folder (sub-folders such as `דוגמאות` are not copied; at most 100 files, 50 MB each; files whose names start with a dot or `~$`, `desktop.ini`
and `Thumbs.db` are ignored; the Windows Hidden attribute is not checked). `write_docx` uses only `zipfile` (no new dependency), right-to-left, with a settings part so that
Word does not open it in compatibility mode, and creates exclusively. The settings page shows the library path with "פתיחת התיקייה", which makes the library once and opens it.

**Threads (rule 3).** `_inspect` (plan + look), `scan` and `create` run in worker threads through `widgets.run_and_wait` and get
plain data; the preview and the linking are done on the GUI thread. Nothing here touches a remembered path at start-up: the
settings page only builds the library path as a string.

**Not handled.** A program killed in the middle of copying a file can leave a truncated file, which a later run treats as
already there (nothing is replaced). A workspace folder with a very long path can keep the library from being made (an
`OSError`, shown in the preview and on the settings page). `plan` stats the linked paths, so one on a dead share can keep the
worker waiting for the SMB timeout (never the window).

**Not verified.** A real file server or SMB share, a OneDrive folder, a path near 260 characters on Windows 10, and Word opening
every starter file (one was opened in Word 16 on the development PC). The explanations are drafts written from the guide.

## 10a. Recurring tasks, dates of steps and the list for today (owner's requests of 2026-12-13, sections 2, 3 and 7)
Schema 6 holds the columns (`status.recurring`, `task.recurrence_every` / `recurrence_unit`, `task_step.due_date` /
`done_date`); this is the behaviour on top of them. The rules below are enforced in `repo.py` and tested without Qt; the
screens that use them are described at the end of the section ("The screens").

**Recurring tasks (`cycles.py`, `Repo`).** A status may be flagged `recurring` (`add_item("status", name, kind=..., recurring=True)`,
`update_item`); only an open kind (not done, not cancelled) can be. A task whose status is recurring must have both
`recurrence_every` (1..3650) and `recurrence_unit` (`day` / `week` / `month`): `save_task` raises a Hebrew `UserError` otherwise,
and for any other status it stores both NULL. `TaskRow` carries `recurring`, `recurrence_every`, `recurrence_unit` (None unless
the status is recurring) and the property `recurrence_text` ("כל 2 חודשים", "כל שבוע", "כל 3 ימים"). `Repo.advance_cycle`
moves `current_due` by ONE cycle counted from the current due date (not from today: a missed cycle stays missed until the user
presses again) and leaves `original_due`, the first date ever, alone; it refuses a task that is archived, not recurring, with
no cycle or with no due date. NOTHING advances a cycle by itself: a recurring task whose date passed is an open, overdue task
for every screen (`deadline_state` does not know about cycles) and is listed in the window of today. Months keep the day of the
month and are cut back to the end of a shorter one (31 Jan + 1 month = 28 Feb, 29 in a leap year); `series_day_of(original_due,
current_due)` brings a series that started on the 31st back to the 31st (28 Feb -> 31 Mar), unless the user moved the due date
to some other day, in which case the series follows the new day. No history of finished cycles is kept (owner, section 10).

**Dates of steps.** `due_date` and `done_date` are ISO days (no hour), validated with `logic.iso`; a bad one is a `UserError`
naming the step. A step that is not done never keeps a `done_date` (the table has a CHECK), a cross-cutting folder keeps no
date. `save_task` stores the dates as given: it does NOT invent a done date for a step that arrives ticked without one (saving
an old task would stamp today on every step); the editor that ticks a step must fill the day in (`set_step_done` does).
`TaskRow.next_step_due` is the earliest `due_date` among the steps of kind "step" that are not done, from the same query as
the rest of the row.

**The list for today (`today.py`).** `today_tasks(rows, today, participants, me_id=None, minimum=5, rules=None) -> (due,
fillers)`. Candidates: open (not done / cancelled) and not archived tasks, and with `me_id` only those where that person is
the responsible or an additional participant (`participants` = `Repo.task_participants()`). `due`: EVERY candidate whose due
date, or the due date of an open step, is today or earlier (overdue and not-advanced recurring tasks included), however
many. `fillers`: when `due` has fewer than `minimum`, the most urgent other candidates up to `minimum`. Both lists are in the
order of `logic.urgent_tasks` (called with every candidate; `rules` = `Repo.urgency_rules()`), so the window and the dashboard
cannot disagree; `rows` must be derived for `today` (`Repo.all_tasks(today)`), as for the dashboard. The window opens once a day
unless switched off: the three preferences live in workspace.json (`today_enabled`, `today_last_shown` as an ISO day,
`me_id` as a person id), read through `today.should_show_now(prefs, today)` and `today.me_id(prefs)`; the signed-in user
overrides `me_id`. Deleting the person who is `me_id` clears it (SQLite gives his number to the next person added).
`today_tasks` itself treats a `me_id` that names nobody as matching no task; the window (below) is the one
that treats a saved id that is no longer among the active people as "no one" and shows everyone's tasks.

**The screens (stage "recurring and today").**
- *The status "מחזורי".* A new workspace is seeded with a seventh status, "מחזורי" (kind in progress, recurring, last in the
  order); `db._UPGRADES[6]` adds it to a version-6 file that has none and not when the name is already taken
  (`db.RECURRING_STATUS`, `db._recurring_status`). In the status list of the settings, "סוג" offers "מחזורי" right after
  "בתהליך" (`settings_page._status_kinds`): it stores kind in progress with the flag. `settings_lists.Column` got two optional
  functions for that, `read(item) -> value` and `write(value) -> fields`, so one combo can drive two columns. Code that picks a
  status by kind must skip a recurring one (`tools/make_demo_workspace.py` does; a task in it needs a cycle).
- *The task dialog.* When the chosen status is recurring, "כל כמה זמן" (a number 1..3650 and a unit, blank until chosen)
  takes the place of the note about the original due date in the same grid cells (so the window does not grow: its minimum
  stays 1000x620), and "למחזור הבא" joins the buttons at the bottom (a saved task only). Both read what is on the form: the
  button refuses (`NOT_SAVED_FOR_CYCLE`) while the status, the due date or the cycle differ from what is stored, then asks
  through `AppContext.next_cycle(task_id, parent)`, which previews with `Repo.cycle_preview(task_id) -> (current, next)` ("מועד
  היעד יעבור מ־... ל־...", "למחזור הבא" / "ביטול") and only then calls `Repo.advance_cycle`. `recurrence_every` and
  `recurrence_unit` are in `KEPT` (a form that does not show them keeps them) and `_collect` sends them only for a recurring
  status.
- *The tasks page and the table.* The footer button and the item of the right-click menu "למחזור הבא" (after "סימון כהושלמה")
  are offered for exactly one recurring task; a recurring row shows the refresh icon and the tooltip "משימה מחזורית: כל N ...".
- *Steps (`steps_editor.py`).* The item data carries `DUE`, `DONE_ON`, `TYPE_STEP` and `TICKED` (roles `UserRole + 30..33`,
  clear of the roles of `stage_picker`), and `steps()` returns `type_step_id`, `due_date` and `done_date` besides the old keys, so
  opening and saving a task no longer loses them (`tests/ui/test_cycles_ui.py`). Under the list a small panel (two
  `NullableDateEdit`s, "יעד" and "בוצע"; none for a folder) edits the selected step; the "בוצע" field is enabled only for a ticked
  step. Ticking in the editor sets the done day to `StepsEditor.today()` unless the step already has one, unticking clears it; a
  rename is not a tick. A step row shows "עד dd/mm/yyyy" or "בוצע dd/mm/yyyy" muted at its end (`_StepDelegate`, the title is
  elided first). `tasks_page.mark_done` passes today to `Repo.set_step_done`. `Repo.task_work_steps()` returns four values per
  step (title, done, due, done day) for the Excel export.
- *Excel.* The column "כל כמה זמן" (after "סטטוס"; 22 columns in all) is written as the words (`cycles.recurrence_text`) and
  read back with `cycles.parse_text`; an import row with a recurring status needs a valid cycle, a cycle on any other status is
  a row error, and a row without a status takes the first not-started status. A step line may end with `(יעד 01/12/2026, בוצע
  02/12/2026)`; a date that cannot be read, or a done date on an unticked step, is a problem of the row naming the step.
- *The window "משימות להיום" (`ui/today_dialog.py`).* `open_once_a_day(ctx, parent) -> TodayDialog | None` is called from
  `MainWindow` `TODAY_DELAY_MS` (1.5 s) after the window is built, so the page paints first; it opens nothing (and does not
  record the day) when the preference is off, the day was shown, the window was closed meanwhile, or there is nothing to list. It is
  non-modal (the user can work behind it), deleted on close, closed with the workspace, refreshed on `ctx.data_changed`, and a
  double click opens the task in `ctx.edit_task`. Columns: name, status, due date (coloured as in the table), the responsible,
  and the due date of the next step when it is today or earlier; the fillers come after a separator row, muted. Without a login
  there is an "אני" combo (the active people, blank = everyone) that writes `me_id`; with a login `ctx.me_person_id()` is "me"
  and the combo is hidden; a saved id that is not among the active people is "no one". The check box "להציג חלון זה בכל
  פתיחה..." writes `today_enabled`; "שמירת טיוטה ל־Outlook" calls `mail_ui.send_today_dialog`. `tests/ui/conftest.py` sets
  `main_window.TODAY_DELAY_MS` to a huge value for every UI test, so a test window never shows it by itself. The day is
  recorded per workspace, not per user: after `switch_user` the window is not shown again the same day (and `switch_user`
  closes a window that is open, so nothing of the user who leaves stays in view). The settings section "משימות להיום"
  (`ui/settings_today.py`) has the same switch and the same "אני" (both are preferences, so the window and the section follow each
  other through `ctx.prefs_changed`) and the button "פתיחת החלון עכשיו" (`today_dialog.open_now`: opens it even when it is switched
  off or has opened today, writes no record of the day, brings an open one to the front).

**Steps of a task type with folders and formats (owner's request of 2026-12-13, section 4 of `docs/OWNER_REQUESTS.md`;
`step_formats.py`, `folders.plan_type_steps`, and the `type_step_*` methods of the repository; the screens are described below).**
A default step of a task type has a `mode` (`auto`: every new task of the type gets it, as before; `suggested`: it is only offered
and the user picks), a `folder_name` ("" = none; at most 60 letters, a name Windows can use, otherwise a UserError) and attached
formats: files and folders chosen on the owner's PC, which `step_formats.attach` COPIES into
`<workspace>\פורמטים\<type name>\<step title>\` (so they travel with the workspace; whoever cannot open the workspace sees nothing)
and returns their path relative to the library, which `add_step_format` stores (`type_step_format.rel_path`). The copy is the slow
part, so it runs in a worker thread and the row is written afterwards on the GUI thread. Rules of the copy: exclusive create, so
nothing is overwritten (a taken name becomes `name-2.ext`, `folder-2`); a copy that fails half way is removed again (it is the
call's own), and then nothing was attached; the library is made first (with its starter files) if it is not there, but not for
an attach that is refused; only plain files and folders are copied, a link (symlink or junction) or any other kind of item
refuses the whole item, also one inside a folder; an item inside the library, or that holds it, is refused; at most 2000 files
and 500 MB per attached item; no path in the library may pass 259 characters (UTF-16 units); `.hidden`, `~$x`, `desktop.ini`,
`Thumbs.db` inside a folder are left out; a folder with no file in it is refused (only files are made, with their folders as
needed). Removing a format, a step, or a whole type deletes rows only (`ON DELETE CASCADE`): the copied files stay.

`repo.save_task` keeps, per step, `type_step_id` (a column `task_step.type_step_id REFERENCES task_type_step ON DELETE SET NULL`,
added to the shared version 6): the default step the task step came from. It is a column and not a prefix of `task_step.ref`
because a deleted default step must cut the link by itself (SQLite hands the same id out again) and `ref` is the catalog entry
for every other code. `save_task` drops an id that does not exist. The folder question is only asked for a step with a
`folder_name` or formats (`folders.type_step_folder(row)` is the name offered, "" for no question).

The folder of a task is made by the SAME machinery as the guide's: `folders.plan_type_steps(task_folder, steps, library)` returns
`Item`s (the task folder first, index -1; then one per step with `Item.attached` = the relative paths, `Item.source` = the
library), `look()` shows the preview (`adds` are the files that would be added, a file inside an attached folder as
`folder\file`) and `create()` makes the folders and copies the files, never overwriting, merging into a folder that exists
(only what is missing is added), never raising: an attached item that is not there any more, is not a plain file or folder or is
over the limits comes back in `Outcome.refused` as `name (reason)` and the rest is still copied; a file whose path would pass 259
characters is an `error` of its item. A path from the database that is not a clean relative one (`logic.relative_path`: no
drive, no root, no `..`, no `:`) is refused the same way and never read. These folders get no explanation file.

**The screens of the type builder (`ui/settings_steps.py`, `ui/stage_picker.py`, `ui/type_folders.py`, the steps editor and the
task dialog).**
- *Settings, "שלבי ברירת מחדל" (`settings_steps.StepsSection`; it replaces the old class of `settings_lists.py`, the page still has
  13 sections).* A chooser of the active task types, ending with "סוג חדש..." (`repo.add_item("task_type", name)`), a table
  (number, step, "הוספה למשימה" = אוטומטי / מוצע, folder name, number of formats) and under it the formats of the selected
  step. Every edit saves the whole list with `repo.set_type_step_rows`, which keeps the id of a step that is renamed or moved
  (so its formats and the links of existing tasks stay); a blank title is a UserError. Removing a step asks first. "הוספת
  פורמט..." (file / folder) picks with the native dialog, runs `step_formats.attach` in a worker thread (`widgets.run_and_wait`)
  and writes the row (`repo.add_step_format`) on the GUI thread; "הסרת פורמט" asks first and removes the row only ("רק
  הקישור ייעלם, הקובץ בתיקיית הפורמטים לא יימחק"). A format is opened with `step_formats.format_path` (a path that is not a
  clean relative one is refused with a message) through `widgets.open_file` / `widgets.open_folder_in_explorer`.
- *Picking the steps (`stage_picker.TypeStepPicker`, `choose_type_steps(parent, offered, present)`).* One window for the types
  without a guide, in two groups ("שלבים אוטומטיים", "שלבים מוצעים"); a step is ticked when it is in the task already or, in a
  new task, when it is automatic. The result is the ticked rows in the order of the type. The button "התאמת שלבים" of the steps
  editor stays where it was and is enabled when the type has a guide OR any suggested step (`StepsEditor.set_offered`);
  the guide flow is untouched. `StepsEditor.add_type_steps(rows)` puts a picked step after the last present step that
  comes before it in the type, otherwise before the first that comes after it, otherwise at the end of the steps of the
  type; steps typed by hand keep their place. The step dict carries `type_step_id` (item data `TYPE_STEP`) to `save_task`;
  `steps()` and `set_steps` copy it and nothing else is rebuilt from a fixed list of keys. `append_missing(rows)` takes
  type-step rows now (a step already there is recognised by `type_step_id` or by its normalised title) and the menu item
  "העתק שלבי ברירת מחדל" copies only the AUTOMATIC ones.
- *The folder question (`type_folders.py`, `TaskDialog._make_type_folders`).* Asked ONLY when a NEW task has a folder in its field
  and a step that has a folder name or formats (`type_folders.owners`), and not for a step whose folder is linked already
  (`linked_folder`: a document of the step is a folder directly inside the task folder with the offered name; stored text
  only, nothing is looked up on the disk). With no task folder the program says nothing when the task is created; the menu
  item "יצירת תיקייה עם הפורמטים..." of one step explains that the task needs a folder. The text is "ליצור תיקייה בנושא זה עם
  הפורמטים והדוגמאות המוכנים?" (plural for several steps, which are listed with the name of the folder) with "תצוגה
  מקדימה", "שינוי שם התיקייה..." (`widgets.ask_text`, the name goes through `logic.safe_folder_name`) and "לא עכשיו"; Esc is
  "לא עכשיו" and the task is saved with no folders. The preview and the creation are the old ones
  (`folders_dialog.review`, `folders.plan_type_steps`, the worker thread of `_review_and_create`), shared with the
  checkbox flow; "חזרה לעריכה" in the preview keeps the dialog open. Order in `_save`: the checkbox flow, the choice of
  the task's location, then this question, then `save_task`; so the question sees the final folder and the final steps.
  The folder made is linked to its step like any other (`StepsEditor.link`).
- *Decision: the old `folders.plan()` skips the steps of the type that have their own folder.* A step dict with a true
  `own_folder` gets no numbered folder from `plan()` (it keeps its number, so the numbers and indexes of the others do not
  move). The dialog sets it for the steps `type_folders.owners` returns, so a task with the checkbox "יצירת תיקיות למשימה
  ולשלבים" and a step with its own folder does not get the same files twice, in a numbered folder and in the step's folder;
  the step's folder is made by the question that follows.
- *No file is ever opened (version 1.1.2; 1.1.0 and 1.1.1 had `widgets.open_file`, which opened a file by its default program
  and refused 43 program and script types).* The program opens FOLDERS only, as 1.0.0 did: `widgets.open_folder_in_explorer`
  does the worker-thread status check and the one `os.startfile` call (`_open`), on a folder; a path that is a file gives the
  folder that holds it. A ready format is offered in the menu of a step as "הצגת הקובץ בתיקייה" (one format) or "הצגת קובץ
  בתיקייה" (a list), and in the formats list of the settings (double click, and "פתיחת התיקייה" in its menu); both show the
  folder of the copy in the library. With no file opened the list of refused types has nothing to guard and is gone.
  `QDesktopServices` is not used anywhere. No new process-spawning code (`packaging/build_check.py` still passes).
## 10b. Updates of a task (the owner's request of 2026-12-14, version 1.1.1)
The owner wanted to follow a task without making a new task for every news: a **journal of updates** (free text + a day) that
belongs to the task as a whole or to one of its **steps** (the "sub-tasks"; a task inside a task was NOT built: filters, counts,
recurring tasks, the organisation view, Excel and reports all assume a flat list of tasks). The word "update" is used because
"status" is the fixed status list of the program. Table `task_update` (section 3), API `add_update`, `change_update`,
`delete_update`, `task_updates` (section 4).
- *Identity of steps.* An update is tied to a step by its id, so `save_task` keeps step ids (section 3) and the steps editor
  carries each row's stored id (`STEP_ID`, `UserRole + 34`) from `get_task` to `save_task`; a row made by hand or from a guide has
  none. A step that is removed (or becomes a folder) leaves its updates in the task with its old title in `former_step`: they are
  shown as "<title> (שלב שהוסר)" and never deleted with the step. `change_update` with no step keeps that title; a real step moves
  the update away from it (an update of a removed step cannot be sent back to "the whole task").
- *The tab (`ui/updates_tab.py`, `UpdatesTab`, the tab "עדכונים (N)" of the task dialog after "תאריכים").* Two rows to add: "שייך ל"
  (the whole task or a step of the form; a step that is not stored yet is greyed: "יופיע כאן אחרי שמירת המשימה") and the day
  (today of the context), then the text (one line, Enter adds) with "הוספה". Two views of the same list: "לפי תאריך" (a table,
  newest day first) and "לפי שלב" (a tree: the whole task, then EVERY step of the form in order, also one with no update, then the
  removed steps; each group says how many updates and the latest day) so that steps that run in parallel are seen together;
  "הצג" narrows both. A row is edited by a double click or Enter, the right mouse button gives "עריכה..." and "מחיקה..."; Delete
  deletes, always after a question whose default answer is "ביטול". Selecting a stored step in the steps list presets "שייך ל".
- *Written at once.* An update is a journal entry, not a field of the form: it is stored when added, edited or deleted, whatever the
  dialog's save or cancel does (a tip on the add button says so; the dirty check ignores updates). A task that is not saved yet has
  no updates and takes none ("אפשר להוסיף עדכונים אחרי שמירת המשימה"). The tab shows the steps the form has now, so a rename not
  saved yet shows in the tab.
- *Not built (deliberately, version 1.1.1 is small):* updates are not in the Excel export or import, the workspace workbook, the
  Outlook draft, the task table (no "last update" column) or the today window; so a journal write calls `Repo._write(notify=False)`:
  `on_change` is not called (no page refresh, the Excel workbook is not marked stale), but `dirty` is set (the backup at close
  still happens). A later feature that shows updates somewhere must switch that on. A task's deletion question names them
  ("המחיקה כוללת את השלבים, את העדכונים ..."). Backups hold them (they are in the database).

## 11. Organisation, users and login (`org.py`, `ui/login_dialog.py`, `ui/settings_org.py`)

**What it is, and what it is not.** A tree of units (any depth; the owner's words: branch, section, team) and people placed in it
with a role. A person with a role and a personal code is a *user*; while at least one code exists the program asks for a code
before a workspace shows anything, and the tasks shown are filtered by the user's place. **This is a view filter, not security.**
`workspace.db` is not encrypted: anyone who can open the file can read every task. Real separation between units is the
permissions of the operating system on the folders of the file server. The settings section, the key window and the README say
so in Hebrew, and nothing may claim more.

**Data (schema v6, no change).** Table `org_unit(id, parent_id, name, root_folder, sort)`; columns of `person`:
`unit_id`, `role` (`branch_head`, `section_head`, `team_head`, `member`), `code_hash`, `issuer_rank` (P2's; read for the header).
The tree is rejected when it would have a cycle or two units of one parent with one name (any letter case). A unit with units or
people (directly in it) is not removed: the message counts them. `root_folder` is only text here (opened in Explorer from the
section through the worker-thread helper of the folder field; never looked up at start-up).

**Codes.** One code per user, at least 4 characters, stored as PBKDF2-SHA256 with its own salt (10 000 rounds, because the login
compares the typed code with the hash of every user: 200 000 rounds, which `logic.hash_password` uses for the settings password,
took 68 ms each on the development PC, too slow for old machines). The code identifies the user, so two users cannot have
the same code (the refusal does not say whose it is). The first code of a workspace must be a branch head's, and while any code exists
a branch head with a code stays (removing or demoting the last one is refused). **Lockout:** after 5 wrong codes in a row the login
waits 30 s, doubling with each further wrong code up to one hour; it is kept in memory only (`org.LOGIN_LOCKOUT`, one for the
whole program), so a restart forgets it, and it applies to the wrong recovery keys too.

**Recovery key.** The first code makes a 16-character key (alphabet without `I O 0 1`, four groups joined by dashes). It is shown
once (`KeyDialog`, closed only by "שמרתי את המפתח") and only its hash is stored (setting `org_recovery`). "שכחתי את הקוד" asks for
the key and a branch head, and sets a new code for him. Without the key and without a code the organisation stays locked, like the
settings after a lost settings password; removing the last user with a code turns the login (and the stored key) off.

**Who is shown what (`visible_tasks`).** A task belongs to the unit of its responsible person, else of the person who entered it,
else to nobody's unit. A branch head sees the whole subtree of his unit (and the tasks of nobody's unit); a section head or
a team head sees his unit and everything below it; a member sees his own unit only. Whatever the unit, a user always sees the
tasks where he is responsible, a participant, the task giver or the enterer. A user who disappeared sees nothing.
The filter is applied once, in `AppContext.tasks()` (so `filtered()`, the search, the pages, the exports and the summaries follow it),
when `Workspace.user_id` is set. There is no login with no code, and then the program opens exactly as it did before: the
test `test_a_workspace_without_codes_opens_with_no_login_window_at_all` pins it.
*What is not filtered:* the shared workbook holds every task, so it is refreshed only by `sees_everything` users (the branch head
of the only top unit); the others get an explanation and the "stale" button is hidden for them. The duplicate check of the Excel
import and the usage counts in the settings lists still count tasks the user is not shown.

**Where the login happens.** `LauncherWindow._opened` calls `login_dialog.log_in(workspace, parent)` before `workspace_opened` is
emitted (cancel closes the workspace and stays at the launcher), `MainWindow.switch_user()` ("החלפת משתמש" in the menu of the user
chip at the right edge of the header) calls it again with the pages hidden (cancel closes the workspace). The identity is
`Workspace.user_id`; `AppContext.me_person_id()` returns it, `ctx.user` re-reads the person, `ctx.log_in(user_id)` changes it and
redraws. **Code that creates a task for a logged-in user must set `enterer_id = ctx.me_person_id()`**, otherwise a member may not see
the task he has just made.

**Who edits.** While nobody has a code anybody may (the first set-up: one person, the name of his branch and his code, all or
nothing); afterwards only a logged-in branch head. Others see the same tables, read-only. Nobody changes his own place or removes
himself while others have codes.
