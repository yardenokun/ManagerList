# מנהל-יסט (Manager-ist)

**מנהל-יסט** (manager + list) is a small, local, offline task and project manager for general use, not only for research.
Hebrew-only, right-to-left, Windows desktop. Its data stays on this computer and it never connects to the internet.
**Version 1.1.3.** One program file (`Manager-ist.exe`) or, from the same build, the same program as a folder in
`Manager-ist.zip` (see "Version 1.1.3", "Version 1.1.2", "Version 1.1.1", "Version 1.1.0" and "Version 1.0.0" below); no installation, no Python, no database software. (The Python package in the source is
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
- **Three pages:** dashboard (14 filters, 6 summary cards, interactive donut with 8 groupings (a click on a slice filters the page, a back button takes the last chart click back), urgent tasks with
  configurable ordering, compact task table), tasks (sortable, searchable, filterable, configurable columns, mark done,
  archive, delete any selected tasks for good ("מחיקה..." in the context menu: asks first, says it cannot be undone and
  offers the archive instead; the Delete key still archives; "ריקון הארכיון..." beside "הצג ארכיון" deletes the whole archive,
  after the same question), open the linked folder ("פתח תיקיית פרויקט" for a task whose type carries the engineering-project
  guide), export the filtered or the selected tasks) and settings (14 sections, the last one is the password: people, task types, default steps, subjects and subtopics, statuses, priority orders, ranks of the task givers, the window of today, urgency rules,
  alerts and deadlines, paths and folders (with "back up now"), display, organisation and users).
- **Task dialog:** all listed fields, save / save and add another / cancel. The execution steps are always visible beside the form
  (not in a tab), kept plain on purpose (few buttons): "+ שלב" adds a step, a tick marks it done, and "· 3/5" after the
  heading shows how many are done (the tooltip spells it out). Renaming, moving up or down and removing are in the menu of
  the right mouse button (or the menu key); Delete removes too. **Every removal asks first** ("הסרה" / "ביטול"): a step, a
  folder of the guide, a linked document or folder, and unticking in "התאמת שלבים"; the question names what goes and says
  that the files themselves are not deleted. A task itself is never deleted here (the tasks page has "מחיקה..."). Under the list, the
  selected step shows "מסמכים · <name of the step>" with "+ מסמך או תיקייה": several documents and folders per step (only
  their locations are kept, the files are never read or copied); a double click or Enter shows the folder in Explorer (for
  a document, the folder that holds it) and never runs a file, and the right mouse button offers "פתיחת התיקייה" and
  "הסרה מהשלב". Nothing is selected when a task is opened, so this part shows only after a click on a step. A new task
  starts with the steps of its type (the guide's stages for an engineering project, otherwise the type's default steps),
  which can be edited freely. The menu of the steps also offers "העתק שלבי ברירת מחדל של סוג המשימה", which adds the
  default steps that are missing. The button "התאמת שלבים" is always there: dark when the type has a guide or suggested default
  steps (see "Steps of a task type"), light grey and not clickable for any other type. The copying is the opposite: in the menu of a step row it stays and is greyed out for a type
  with a guide, and the menu of the empty space below the rows offers it only when it works. The
  form is in this order (the owner's): שם המשימה, סוג משימה, נושא, תת־נושא, אחראי משימה, מועד יעד (תג"ב), עדיפות, סטטוס and
  the task's folder, always visible; below them the tabs "תיאור" (תיאור המשימה), "אחריות" (נותן משימה, מזין משימה, משתתפים
  נוספים, each with a "+" to add a person) and "תאריכים" (התחלה, יעד מקורי, השלמה). A field marked "*" (name, type, responsible,
  priority, status) must be filled in: saving without it says which ones are missing and moves to the first. The old
  columns notes, project and date received are no longer on the form or in the lists, the filters, the donut or Excel; what an
  older workspace has stored in them is kept untouched in the database. The task's folder
  ("תיקיית המשימה") sits under the status: one button "בחירה ▼" offers "בחירת תיקייה קיימת…" and "תיקייה חדשה
  בשם המשימה…", with "פתיחה" and the box "יצירת תיקיות למשימה ולשלבים" beside it (see "Folders of a task"). Choosing a
  single document is no longer offered here: documents belong to the steps. Saving a task with no folder asks "למשימה אין
  תיקייה. האם יש תיקייה למשימה?" (choose an existing folder / make a folder / no folder): not every task needs one. The
  question is skipped when any step of the task has a document or a folder. The responsible list ends with "אחר..." and the issuer and the enterer have a "+" button: each asks for
  the name of a new person. Three people are independent and optional: the **issuer** (נותן המשימה: who gave the task,
  e.g. a senior commander or a manager), the **enterer** (מזין המשימה: who put it into the system, not necessarily the
  issuer and not necessarily the one who does it) and the **responsible** (אחראי משימה). The enterer is chosen from the
  same people list; it is empty unless somebody is logged in (a workspace with users: then it is the user who creates or imports the
  task), and "save and add another" carries it over to the next task of the same series, like the issuer; it has a filter, a grouping and an optional table column like the issuer, and
  it is in the Excel export and import.
- **Engineering projects (task type "ניהול פרויקט"):** the type carries the owner's engineering-project guide: 12 stages
  (01-12) and 5 cross-cutting folders (00, 13-16). A new task of this type starts with the 12 stages as its steps, in the
  guide's order and without dates of their own (only the task has a deadline). Every row shows the Hebrew name and a "?":
  resting the mouse on it explains the stage, with its English name (for example "Specification & Plan"), its documents
  with their short English names (SOW, RFI, PDR, ...) and the guide's notes on it; English appears only there.
  "התאמת שלבים" opens the whole guide as one list: what is ticked is in the task. Unticking removes a stage or folder after
  one question (answered "ביטול", nothing changes); ticking adds it where the guide puts it. Quick choices "פרויקט מלא",
  "בלי רכש", "רכישת מוצר מדף"; their tooltip carries the guide's general advice. The chosen folders sit in a folded group
  "תיקיות רוחביות" under the steps: they hold documents and folders like a step but have no tick box and do not count in
  the progress. Nothing is created on disk unless the box "יצירת תיקיות למשימה ולשלבים" is ticked (next bullet); otherwise
  only links are kept, as everywhere. A renamed stage keeps its explanation; steps typed by hand work as before. The
  explanations are drafts written from the guide, for the owner to check.
- **Folders of a task (requested 2026-12-12):** tick "יצירת תיקיות למשימה ולשלבים" in the task dialog and save. A preview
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
  Put the organisation's own forms in the folder of the stage (`פורמטים\ניהול פרויקט\04_מפרט ותוכנית עבודה`; for a step
  typed by hand or a type without a guide `פורמטים\<name of the type>\<name of the step without its number>`);
  sub-folders such as `דוגמאות` are not copied, and at most 100 files of 50 MB each go into one folder. A step that is linked
  to a numbered folder in the project folder keeps that folder, so saving again never makes a second one. Choosing an existing project folder with "בחירת תיקייה קיימת…" reads
  its numbered sub-folders (`05_רכש`) and offers to link them to the matching steps (a folder with no matching step can add
  one; dates such as `12.03.2024 ישיבה` are not taken for steps); nothing on disk changes, and there is no file listing in the
  program (a double click on a linked folder opens Explorer). When the parent folders of a typed project path do not exist
  they are created too, and the preview says so and counts them; a drive or share that is not there is refused. If the project
  folder cannot be made, nothing else is attempted and one message says why. Not verified: a real file server, OneDrive folders, paths near 260 characters on Windows 10.
- **Steps of a task type, with folders and formats (requested 2026-12-13):** the settings section "שלבי ברירת מחדל" has a
  chooser of the type (with "סוג חדש..." at the end) and a table of its steps: the name of the step, "הוספה למשימה"
  (אוטומטי: every new task of the type gets the step, as before; מוצע: it is only offered), "שם תיקייה" and the number of
  formats. Under the table the formats of the selected step: "הוספת פורמט..." copies a file or a folder you choose into the
  formats library (`פורמטים\<type>\<step>`, so it travels with the workspace; the copy runs in the background and nothing is
  overwritten), a double click or the right mouse button opens the file or its folder, and "הסרת פורמט" asks first and removes
  only the link: the copy in the formats library is never deleted. Removing or changing a step never changes a task that
  already exists. In the task dialog the button "התאמת שלבים" now also works for a type with suggested steps (the automatic
  ones are ticked, the suggested ones are not) and the guide of an engineering project works as before. When a NEW task has a
  folder and a step with a folder name or formats, saving asks "ליצור תיקייה בנושא זה עם הפורמטים והדוגמאות המוכנים?"
  (the name can be changed, a preview is shown, and "לא עכשיו" saves the task without it); the menu of a step offers the same
  for an existing task ("יצירת תיקייה עם הפורמטים...") and says what is missing when the task has no folder. The menu of a
  step also offers "פתיחת התיקייה" (the folder made for it) and "הצגת הקובץ בתיקייה" (the folder of a ready format; version 1.1.0
  and 1.1.1 had "פתיחת הקובץ", which opened the file itself: since version 1.1.2 **the program never opens a file, only folders**).
  Not verified: real file servers, OneDrive folders and the native file dialogs (tests replace them), and the showing of a folder by
  Windows (the call is replaced in the tests).
- **Upgrading a workspace:** a workspace made by an earlier version is brought up to date when it is opened (version 2
  added "מזין המשימה", version 3 the documents and folders of the steps, version 4 the engineering guide, version 5 the
  owner's list of 12 task types: the types a workspace lacks are added at the end, none is renamed or removed, and the
  guide is attached to "ניהול פרויקט"). The write lock is taken first, then a copy of
  the old database is saved as `backups\old-v<old version>-<date>.db` (it is not one of the 10 rotating backups, so nothing deletes it, and the name of an existing
  file is never reused), the change is made in one transaction, and a notice names the copy. A workspace that cannot be
  written (write-protected, or locked by another program) is not touched and no copy is made. Older versions of the
  program refuse an upgraded workspace.
- **Rank of the task givers and the personal report:** every person can get a rank (1 = the most senior, equal ranks
  allowed, empty = none) in the settings section "דרגות נותני משימה"; a new workspace orders the urgent tasks by
  priority, then this rank, then the deadline (an older workspace keeps its stored rules and can switch the criterion
  on in "כללי דחיפות"). The menu "ייצוא" > "דוח משימות לאדם..." shows the open tasks of one person (as responsible or
  participant) by the deadline, lets you drag the rows into an order of your own (saved per person) and writes them to
  an Excel file. No Word file yet.
- **Settings password:** optional, per workspace (section "סיסמה"). While one is set the settings page shows only a lock
  screen until it is typed in; the choice is kept for the session. It guards the program, not the file: the database is
  not encrypted, so anyone with the workspace folder can bypass it. A lost password cannot be recovered in the program
  (delete the row `settings_lock` from the table `setting` of `workspace.db` with any SQLite tool). Adding a person from
  the task dialog does not need it.
- **Organisation and login (settings section "מבנה ארגוני ומשתמשים"):** a tree of units (branch, section, team, any depth, each with
  a shared root folder that opens in Explorer) and people with a unit, a role (branch head, section head, team head, member) and a
  personal code. Once a code exists, a workspace asks for a code when it is opened ("החלפת משתמש" in the menu of the user at the
  right edge of the header changes the user), and every page, search and export shows only the tasks of the user's unit (a branch
  head: the whole branch; a member: his own unit) and the tasks where he is responsible, a participant, the task giver or the
  enterer (the numbers "used by N tasks" in the settings and the duplicate check of an Excel import still count every task of the
  workspace, and every settings section stays open to a logged-in user). After 5 wrong codes the login waits 30 seconds, doubling each time. The first code makes a recovery key that is shown once
  ("שכחתי את הקוד" asks for it); without the key and a code the workspace cannot be opened in the program (the way out
  is the one for a lost settings password: set the column `code_hash` of every row of the table `person` of `workspace.db` to
  an empty text with any SQLite tool; the units and the roles stay). **This is a view filter, not security:** the
  database file is not encrypted, so anyone who can open the workspace folder can read every task; real separation is the
  permissions of the operating system on folders of the file server. The shared workbook holds every task, so only a branch head who sees every task (one top unit) refreshes it. With no code, nothing changes.
- **Excel:** export all, filtered or selected tasks (right mouse button on the task list), refresh the workspace workbook, import with preview, column mapping,
  duplicate handling and an approval step (there is no project import any more). The "הוספת משימה" button opens a menu:
  "משימה חדשה", "העלאת רשימת משימות מקובץ Excel…" and "הורדת תבנית לרשימת משימות…" (Ctrl+N still opens the new-task dialog;
  the template is also in the "ייבוא" menu). The template has the sheet "הוראות" (how to fill it, the status and priority
  names of the workspace, what is created and skipped) and the sheet "משימות" with the header row only, one task per row.
  Its columns, in order: שם המשימה (the only mandatory one), תיאור, סוג משימה, נושא, תת־נושא, נותן המשימה, מזין
  המשימה, אחראי משימה, משתתפים נוספים (names separated by ;), תאריך התחלה, מועד יעד מקורי, מועד יעד (תג"ב),
  תאריך השלמה, עדיפות, סטטוס, כל כמה זמן (the cycle of a recurring task, e.g. "כל 2 שבועות"), שלבי ביצוע (one step per line in the cell, a done step starts with "✓ ",
  its dates may end the line: "(יעד 20/06/2026, בוצע 15/06/2026)"), תיקייה. A file made
  from an older template is still read: its header "מועד יעד נוכחי" is recognised as מועד יעד (תג"ב), and its columns פרויקט,
  תאריך קבלה and הערות are ignored.
- **Colours:** a button in the sidebar (and one on the launcher) switches the whole program between the light theme and a dark grey one; the choice is remembered in `%LOCALAPPDATA%\Manager-ist\app_settings.json`. The native Windows file and folder pickers are drawn by Windows; they were not looked at in the dark theme.
- **Windows:** every window and dialog has minimize / maximize / close and can be resized freely. The close button of
  the main window ends the program; "close workspace" in the sidebar returns to the launcher.
- **No administrator rights needed:** the exe asks Windows for none (manifest `asInvoker`, checked by every build), uses no
  registry, `Program Files` or services, and writes only to the workspace folder you choose, to `%LOCALAPPDATA%\Manager-ist`
  (the recent list, the theme) and to `%TEMP%` (the one-file exe unpacks itself there when it starts; the folder form unpacks nothing); the only other things it
  ever writes are the folders and files of "Folders of a task" (only after you confirm the preview, only in the project folder
  you point at), the small test files of the shared-folder probe, into the folders you point that probe at, and (command line
  only, no console, no `--out`) a copy of the probe's report in `%LOCALAPPDATA%\Manager-ist\probe-report-<time>.txt`.

Screenshots (fictional demo data) are in [docs/screenshots](docs/screenshots) (`task_dialog_project_new.png`,
`task_dialog_project.png` and `stage_picker.png` show an engineering project; `task_dialog_folders_box.png` the box that
makes the folders, `folders_preview.png` the preview shown before anything is made, `add_task_menu.png` the add menu;
`assignment_dialog_1366.png`, version 1.1.3, the box of "הכנת הודעה להעתקה"). Most were taken before the task form was
reordered and the project, notes and date-received fields were removed, so the screenshots of the task dialog and of the
lists are out of date until they are made again.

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

## Recurring tasks, dates of steps and the list for today (the owner's requests of 2026-12-13)

- **Recurring tasks:** a new workspace has a status "מחזורי" (in the settings the kind "מחזורי" makes any status recurring). A task
  in it has "כל כמה זמן" (N days / weeks / months) in the task window. "למחזור הבא" (a button in the task window and under the
  tasks, and in the right-click menu) asks, then moves the due date by one cycle, from the current due date; the program never
  does it by itself, so a cycle nobody advanced shows as an overdue task. A month keeps its day (31 Jan -> 28 Feb -> 31 Mar). No
  history of cycles is kept. Excel has a column "כל כמה זמן".
- **Dates of steps:** a due date and a done date (a day, no hour) for each step, under the list of steps in the task window and
  at the end of the step's row; ticking a step sets the done date to today, unticking clears it. In Excel a step line may end
  with `(יעד 01/12/2026, בוצע 02/12/2026)`.
- **The list for today:** a window "משימות להיום" shown once a day (switchable in the window) a moment after a workspace opens:
  every open task due today or earlier (or with an open step due then), filled up to 5 with the next most urgent ones, in the
  order of "משימות דחופות". Without a login an "אני" field limits it to the tasks of one person (responsible or participant);
  with a login it is that user. The three preferences are in `workspace.json`.

## Updates of a task (requested 2026-12-14, version 1.1.1)

To follow a task without adding a new task for every piece of news, every saved task has a tab **"עדכונים"** in its form: a journal
of updates, each a line of text with a date. An update belongs to **the whole task** or to **one of its steps** (a step is the
sub-task; the steps that run in parallel each have their own updates). Choose "שייך ל" and the day (today at first), write, and press
Enter or "הוספה". It is **not the status** of the task (that stays a fixed list: an update never changes it).

- **"לפי תאריך"**: one table, the newest day first, with the step each update belongs to.
- **"לפי שלב"**: the same updates grouped: the whole task, then every step in order, also a step with no update, each with its number of
  updates and the latest day, so the steps that run in parallel can be compared at a glance. "הצג" narrows both views to one step.
- A row is edited by a double click or Enter (or the right mouse button, "עריכה..."); "מחיקה..." and the Delete key ask first,
  and the answer that is chosen by default is "ביטול".
- Selecting a step in the list of steps makes "שייך ל" point at it.
- **An update is stored at once**, even if the form is then cancelled (a tip on "הוספה" says so); a task that is not saved yet takes
  updates only after its first save. Renaming or moving a step keeps its updates; a step that is removed leaves its updates in the
  task as "<title> (שלב שהוסר)": nothing is deleted with a step. Deleting a task deletes its updates (the question says so).
- The tab title shows how many updates the task has: "עדכונים (7)".

**Not in this version:** the updates are not in the Excel export, the import, the workspace workbook, the assignment text, the task
table (no "last update" column) or the today window. Backups hold them (they are in the database).

## Version 1.1.3: the Outlook draft is gone, replaced by a message to copy (2026-12-15)

**What is new since 1.1.2, on the owner's decision.** The owner suspected that the import gate's rejection of 1.1.0 and 1.1.1
(see "The owner's import gate..." below) was not about opening a file at all, but about the hand-built `.eml`/MIME draft
itself (base64, `X-Unsent`, encoded-word headers) — the kind of thing a mail-shaped file is built to trigger a scanner on.
So rather than only stop the program from opening that file (1.1.2), the whole feature is removed. It is **not** based on
any detection result (none is known here) and it is **not** a promise that the gate will accept the file.

- *Removed from the code entirely:* `manager_ist/mailing.py` and `manager_ist/ui/mail_ui.py` (294 and 94 lines): the MIME
  building, the `X-Unsent` header, the base64 attachment, the `.eml` file, the save dialog for it. Nothing in the program
  writes a file of this kind any more, in any path.
- *Instead:* "הכנת הודעה להעתקה..." (same places in the menu and the "today" window) builds a short plain Hebrew text —
  greeting, the task's title, its steps numbered, who gave it, its due date, a closing — in `manager_ist/assignment_text.py`
  (pure string functions, no Qt, no sqlite, no file, no network) and shows it in a read-only box
  (`manager_ist/ui/assignment_dialog.py`) with "העתקה ללוח" (copies to the clipboard, `QApplication.clipboard().setText`)
  and "סגירה". A fact a task does not have is left out rather than shown empty.
- *Checked after the change (in the source):* no `mailto:`, no `email`/`smtplib` import, no `base64`, no `multipart`
  anywhere in `manager_ist` (the whole-codebase forbidden-import sweep and a word search both confirm it); the box's own
  code has no file-opening or file-writing call of any kind.
- **Not changed:** the database schema (7), the runtime components (Python, Qt, the libraries), the build tools.

**Compatibility:** the database is still schema 7, so a workspace of 1.1.2 opens in 1.1.3 and the other way round with no
upgrade. The release branch `release-1.1.3` holds exactly the two files below and `SHA256SUMS.txt`; the branches
`release-1.1.2`, `release-1.1.1`, `release-1.1.0`, `release-1.0.0` and the tag `v1.0.0` are unchanged.

```
cd090f40c7c126707ae58ba0b20060464e17fdadc10007f768497c25091967ef *Manager-ist.exe   (25,493,282 bytes)
bbb3de2129cb274515790e84ebc8123704aa536824be8ccad0c13e0700f8ee6c *Manager-ist.zip   (25,346,976 bytes)
```

**What was run on this build (2026-12-15, the build PC only):**

| Check | Result |
|---|---|
| Tests | 60 files, every file run on its own (one run of the whole suite takes too long here): all passed. One exception while running them four-at-a-time to sweep faster: `tests/ui/test_folders_flow.py` crashed once with a fatal error unrelated to this change (code this version did not touch), then passed completely alone — the same kind of one-off crash seen before with `tests/ui/test_task_dialog.py` in the 1.1.2 round; the cause was not found |
| `ruff check .` | clean |
| `build.bat fast` | bundle audit OK (46 of 46 modules of `manager_ist` inside, no network, subprocess or packer modules); self-test of `dist\Manager-ist.exe` passed |
| Fresh unzipped copy of the zip, `PATH` with only the Windows folders, a fresh isolated profile | self-test passed, exit code 0 |
| Fresh copy of the one-file exe, same isolated profile | self-test passed and wrote its result, exit code 0 (1.1.0, 1.1.1 and 1.1.2 each had a fresh copy exit 0 without writing the self-test result on this PC, where Avast Free runs; this run did write it, so the earlier silence is not a fixed rule either) |
| Compared with 1.1.2 (the source tree) | 7 of our files differ: `manager_ist/__init__.py` (version string only), `manager_ist/ui/tasks_page.py` and `manager_ist/ui/today_dialog.py` (point at the new module); `manager_ist/mailing.py` and `manager_ist/ui/mail_ui.py` removed; `manager_ist/assignment_text.py` and `manager_ist/ui/assignment_dialog.py` added. No module of Python or of a library was added or removed; the module count of `manager_ist` stays 46 |
| File properties | FileVersion and ProductVersion are 1.1.3 |
| Inside the files | the exe, the zip and the unzipped folder were searched for the user name, the name of the project folder and of the build PC: nothing found |

**Not verified:** the corporate antivirus and firewall (a new hash needs a new approval by IT), whether the import gate accepts this file, Windows 10 on a clean
machine, an old PC (only a CPU cap was used for the old-hardware work), real network shares and a real mouse drag. The new
dialog was looked at once on a real window (`docs/screenshots/assignment_dialog_1366.png`, fictional data) to check the
Hebrew and the right-to-left layout; the tests answer the rest.

## Version 1.1.2: the program no longer opens files (2026-12-14)

**What is new since 1.1.1, on the owner's decision.** After the import gate rejected 1.1.0 and 1.1.1 (next section) the owner asked for a version
in which **the program opens no file by itself, only folders** (as 1.0.0 did). It is a reduction of what the program does. It is **not** based on
any detection result (none is known here) and it is **not** a promise that the gate will accept the file.

- *The draft message for Outlook* ("שמירת טיוטה ל־Outlook..." in the menu of the tasks and the button of the "today" window; they were called
  "שליחת משימה ב־Outlook..." and "הכנת הודעה ב־Outlook"): a save dialog proposes `<title of the task>.eml`, the program writes the draft
  there in a worker thread (through `<name>.partial`, renamed over the target; the dialog has already asked about replacing a file), then a box
  says where the file is and that nothing was sent or opened, with "פתיחת התיקייה" and "סגירה". The user opens the file from its folder. It is no
  longer written to `%TEMP%`, and `QDesktopServices` is no longer used.
- *The ready formats of a step:* "פתיחת הקובץ" became "הצגת הקובץ בתיקייה" (and "פתיחת קובץ" became "הצגת קובץ בתיקייה") in the menu of a step; in
  the formats list of the settings a double click and "פתיחת התיקייה" show the folder that holds the format, and "פתיחת הקובץ" is gone.
- *Removed from the code:* `widgets.open_file` and the list of 43 refused program and script types (`_PROGRAMS`): with no file ever opened it has
  nothing to guard. The one call that asks Windows to open something is `os.startfile` on a FOLDER (`widgets._open`; a path that is a file gives the
  folder that holds it). The tests fail if `QDesktopServices` or `openUrl` is used anywhere in the program, if `os.startfile` is called anywhere
  but in `widgets._open`, or if the draft code uses the temporary folder again, and they check that no action opens a file.

**Compatibility:** the database is still schema 7, so a workspace of 1.1.1 opens in 1.1.2 and the other way round with no upgrade. A workspace of 1.1.0
(schema 6) is upgraded the first time, after a question and a copy `old-v6-...db`; **a workspace that 1.1.1 or 1.1.2 has upgraded cannot be opened by the
1.1.0 or the 1.0.0 exe.** The release branch `release-1.1.2` holds exactly the two files below and `SHA256SUMS.txt`; the branches `release-1.1.1`,
`release-1.1.0`, `release-1.0.0` and the tag `v1.0.0` are unchanged.

```
863c2d89c1c14790a5c9918e79419a7a44a4f95c3ba246433a458261f0a9f1b4 *Manager-ist.exe   (25,502,461 bytes)
385fd04f62affbd55d53b60366e530c0bd7fce5dc8d30d1ff91ec47de3092e53 *Manager-ist.zip   (25,356,395 bytes)
```

**What was run on this build (2026-12-14, the build PC only):**

| Check | Result |
|---|---|
| Tests | 58 files (22 of the program, 36 of the screens), every file run on its own on the final tree, four at a time (one run of the whole suite takes too long here): all passed. **One exception:** `tests/ui/test_task_dialog.py` crashed once in that first run (a fatal error inside `NullableDateEdit.eventFilter`, code this version did not change, while three other test processes were running) and then passed completely (136 tests, 6.5 minutes) when run alone. **The cause was not found**, so it may come back (the same file also failed once, on another test, in the 1.1.1 round) |
| `ruff check .` | clean |
| `build.bat fast` | bundle audit OK (46 of 46 modules of `manager_ist` inside, no network, subprocess or packer modules); self-test of `dist\Manager-ist.exe` passed |
| Fresh unzipped copy of the zip, `PATH` with only the Windows folders | self-test passed, exit code 0 |
| Fresh copy of the one-file exe | **not verified:** it exited with code 0 **without writing its self-test result**, and the copy was no longer in its folder when I looked again (the same thing was seen with the 1.1.0 and 1.0.0 exes on this PC, where Avast Free is running; its logs were not read, so the cause is not known). The exe that `build.bat` ran from `dist\` did pass its self-test |
| Compared with 1.1.1 (the compiled program inside the exe) | the same 327 modules, none added or removed; 8 of ours differ (`manager_ist`, `mailing`, `ui.mail_ui`, `ui.settings_steps`, `ui.steps_editor`, `ui.tasks_page`, `ui.today_dialog`, `ui.widgets`). In our modules the names `QDesktopServices`, `openUrl`, `gettempdir` and `_PROGRAMS` no longer occur, `tempfile` remains only in the self-test, and `startfile` only in `ui.widgets` |
| File properties | FileVersion and ProductVersion are 1.1.2 |
| Inside the files | the exe (and the strings of its compiled modules), the zip and the unzipped folder were searched for the user name, the name of the project folder and of the build PC: nothing found |

**Not verified:** the corporate antivirus and firewall (a new hash needs a new approval by IT), whether the import gate accepts this file, Windows 10 on a clean
machine, an old PC (only a CPU cap was used for the old-hardware work), a real Outlook (opening a saved draft), real network shares and a real mouse drag.
The new save dialog and the box after it were not looked at on a real window; the tests answer them.

## Version 1.1.1: what is new, compatibility and the files

**What is new since 1.1.0:** the journal of updates of a task and of its steps (the tab "עדכונים", see "Updates of a task" above). Nothing else
changed for the user. For the program: schema 7 (the table `task_update`), and a task that is saved keeps the ids of its stored steps (before,
every save made new ids), so that the updates stay with their steps.

**Compatibility:** the database is schema 7. The first time 1.1.1 opens a workspace of an older version it asks, makes a copy
`old-v<N>-...db` next to it and upgrades the workspace. **A workspace that 1.1.1 has upgraded cannot be opened by the 1.1.0 or the 1.0.0
exe** (they say the file is newer). Keep the copy if an older exe is still needed. The release branch `release-1.1.1` holds exactly the
two files below and `SHA256SUMS.txt`; `release-1.1.0`, `release-1.0.0` and the tag `v1.0.0` are unchanged.

```
447fd1ecd02a432400df2b5b958b0d3989f4b93c08e2a724f5448e49036a8659 *Manager-ist.exe   (25,503,160 bytes)
68894a47df823e672512f32b81c803bf2cbc37b302e1b6083c3d563bc1e7034a *Manager-ist.zip   (25,357,107 bytes)
```

**What was run on this build (2026-12-14, the build PC only):**

| Check | Result |
|---|---|
| Tests | 58 files (22 of the program, 36 of the screens), every file run on its own on the final tree (one run of the whole suite takes too long here); all passed except **one test that failed once**: `test_removing_a_document_unlinks_it_and_leaves_the_file` in `tests/ui/test_task_dialog.py` (PySide6 gave a wrong object for a menu action, in code that this version did not change). It passed three times alone and in a second run of the whole file (136 tests); **the cause was not found**, so it may come back |
| `ruff check .` | clean |
| `build.bat fast` (skips the single-run suite) | bundle audit OK (46 of 46 modules of `manager_ist` inside, no network, subprocess or packer modules); self-test of `dist\Manager-ist.exe` passed and of the unzipped folder passed (9 checks each) |
| Fresh unzipped copy of the zip, `PATH` with only the Windows folders | self-test passed, exit code 0 |
| Fresh copy of the one-file exe | self-test passed once, exit code 0. **Not verified as a rule:** the 1.1.0 and 1.0.0 exes, copied fresh the same way on this PC (Avast Free is running here), exited with code 0 without running the self-test, so one pass does not show that the antivirus will leave it alone |
| File properties | FileVersion and ProductVersion are 1.1.1 |
| Inside the files | the exe archive and the zip were searched for the user name, the name of the project folder and of the build PC: nothing found (the word "OneDrive" is in a message of the program) |
| The new tab on a real window | looked at once on the real Windows platform with fictional data (right to left, the wide text box, both views); the final fixes after that look were checked offscreen only |

**Not verified:** the corporate antivirus and firewall (a new hash needs a new approval by IT), Windows 10 on a clean machine, an old
PC (only a CPU cap was used for the old-hardware work), a real Outlook, real network shares and a real mouse drag.

## The owner's import gate and versions 1.1.0 and 1.1.1 (2026-12-14)

The owner reported that the corporate import gate **accepted 1.0.0 and rejected both 1.1.0 and 1.1.1** ("it identified something"). Which
product, which rule or which detection it was is **not known**: nobody here has the gate's report. What was measured on our own files
(no detection engine was run against them, and nothing was uploaded anywhere):

- Same tools in all three builds (PyInstaller 6.22, Python 3.12, PySide6 6.8.3). 109 of the 111 files inside the one-file exes are
  **byte-identical** in 1.0.0 and 1.1.1 (Python, Qt, the libraries); the other two are `base_library.zip` (same members, same CRCs) and an
  icon that was replaced by two others. The program-loader part of the exe (362,000 bytes) differs in 17 bytes: the build time stamp (twice),
  the checksum and the version resource.
- The only real difference is our own compiled code: 311 modules in 1.0.0, 327 in 1.1.1, the 16 new ones all ours. No module of the standard
  library or of a library was added, and there is still no network, subprocess or e-mail module (the build checks that).
- At start-up alone (the first window, no action) 1.1.1 loads only 3 more of our modules (`cycles`, `org`, `ui.login_dialog`) and the standard
  `calendar` and `locale` than 1.0.0 (measured from the source, offscreen, an isolated profile; not measured on the exe); the draft,
  format-copy and restore code is loaded only when its action is used. So a run that only starts the program sees almost what 1.0.0 showed.
- The new capabilities (all asked for by the owner) that a reviewer or a scanner might read as suspicious by themselves: the program
  writes a `.eml` draft (header `X-Unsent: 1`, base64 attachment) into `%TEMP%` and asks Windows to open it; it opens a copy of a ready
  format with the program Windows chose (43 program and script types are refused); it copies format files and makes folders; it restores
  a backup into a new workspace; it keeps hashed personal codes and a recovery key. The table with the files and what each does and does
  not do is in `docs/NOTE_FOR_IT.md`, which now also asks IT for the gate's report.

**Nothing in the program was changed because of this**, on purpose: without the report any change would be a guess made to get past a
security check, and tuning a build against scanners or against the gate (packing, obfuscating, splitting strings, hiding anything) is
not something this project does (CLAUDE.md rule 12). The route is IT: send them `docs/NOTE_FOR_IT.md` and the public comparison
`https://github.com/yardenokun/ManagerList/compare/v1.0.0...main`, and ask for the gate's report on the two rejected files. If it names a
specific capability, that capability can be changed, or left out of a build, openly and for that reason. Until then 1.0.0 is the file that
was accepted; a workspace that 1.1.x has upgraded cannot be opened by it. The hashes in the "Version 1.1.1" section above are unchanged.

## Version 1.1.0: what is new, compatibility and the files

**What is new since 1.0.0** (all of `docs/OWNER_REQUESTS.md`, from main): the task form of the owner's list, recurring tasks (every N days,
weeks, months or years, with the next cycle made by the program), dates for every step, the "today" window, task types with
suggested steps and ready formats, the rank of the task giver and a personal report per person, deletions that ask first, an
Outlook draft for a task, restoring a backup, and a local organisational tree with codes and a login (a view filter, not
security). The independent review of the final state (six reviewers, then every finding checked by reading and by a test) was
fixed before this build; what was left open is in "Known limitations".

**Compatibility:** the database is schema 6. The first time 1.1.0 opens a workspace of an older version it asks, makes a copy
`old-v<N>-...db` next to it and upgrades the workspace. **A workspace that 1.1.0 has upgraded cannot be opened by the 1.0.0 exe**
(it says the file is newer). Keep the copy if the 1.0.0 exe is still needed.

**The files** (`Manager-ist.exe` one file, `Manager-ist.zip` the same program as a folder; the release branch `release-1.1.0`
holds exactly these two and `SHA256SUMS.txt`, and `release-1.0.0` is unchanged):

```
34a9d8a9ce2e2f95c657a2153469a602246bd46df6f136c6f86fe66c689c2c36 *Manager-ist.exe   (25,478,919 bytes)
d7df3c2f7bae83213ebb496ab4329fadd1efec1f9600e5274c44a2a4ad0dbff3 *Manager-ist.zip   (25,332,580 bytes)
```

**What was run on this build (2026-12-14, the build PC only):**

| Check | Result |
|---|---|
| Tests | 3739 tests in 56 files, every file run on its own on the final tree (a single run of the whole suite takes too long here); the last failures it found (a dialog 1 pixel too wide, three tests that still counted 13 settings sections, one that expected the old urgency rules) were fixed and the files touched afterwards were run again; all passed |
| `ruff check .` | clean |
| `build.bat fast` (skips the single-run suite) | bundle audit OK (45 of 45 modules of `manager_ist` inside, no network, subprocess or packer modules, `asInvoker`); self-test of `dist\Manager-ist.exe` passed (9 checks) and of the unzipped folder passed (9 checks) |
| Fresh unzipped copy of the zip, `PATH` without Python | self-test passed, exit code 0, 6 s |
| Fresh copy of the one-file exe | **not verified:** it exits with code 0 after 6 to 9 s and writes no self-test file. The 1.0.0 exe, copied fresh the same way as a control, did the same on this PC (Avast Free is running here, and the 1.0.0 notes already say it treats a fresh copy of the one-file exe differently); the same exe passed its self-test when `build.bat` started it from `dist\` |
| File properties | FileVersion and ProductVersion are 1.1.0 |
| Inside the files | the exe archive (all 327 modules) and the folder, the zip and its inner zips were searched for the user name, the name of the project folder and of the build PC: nothing found (the word "OneDrive" is in a message of the program) |

**Not verified:** the corporate antivirus and firewall (a new hash needs a new approval by IT), Windows 10 on a clean machine, an old
PC (only a CPU cap was used for the old-hardware work), a real Outlook, real network shares and a real mouse drag. Everything of
the screens ran offscreen.

## Version 1.0.0: which file to use, antivirus and firewall

**The computer it needs:** Windows 10 version 1809 or newer, or Windows 11, 64-bit, and 4 GB of RAM or more (the owner's target: new
PCs and PCs with an Intel i3 that is ten to twelve years old). No Python, no installation, no administrator rights. Windows 7 and
32-bit Windows cannot start it, and a Windows 10 older than build 16299 gets a Hebrew message and the program closes.

**Two forms of the same build** (both in `dist\`, with `SHA256SUMS.txt`; the owner decides which to use):

| | `Manager-ist.exe` | `Manager-ist.zip` |
|---|---|---|
| What it is | one file; at every start it unpacks 100 files (57 MiB) into `%TEMP%\_MEI...`, starts a second process of itself, and deletes the folder when it closes | the same program as a folder: unzip it anywhere you may write and run `Manager-ist\Manager-ist.exe` (101 files, 62.5 MB, next to an `_internal` folder); nothing is unpacked, no second process |
| Size | 25,307,449 bytes | 25,161,793 bytes |
| Start to the first window on the build PC (i5, SSD) | about 2.1 s (measured on an earlier build of the same kind) | 0.4 to 0.7 s (this build, a fresh unzipped copy) |
| Avast Free 26.11 on the build PC (definitions of 2026-12-12) | every fresh copy that was started there was stopped (frozen, killed or deleted, roughly ten runs, this file included), as was a ten-line PyInstaller "hello world" exe: it is the one-file format, not this program | 4 of 4 fresh unzipped copies ran the self-test, showed the window and closed normally; the same exe was deleted when a timing script started it three times in a row and killed it by force each time (an earlier scratch build and this build, both) |

The detection that Avast gave (also for the hello-world exe) is `IDP.HELU.PSD11`, a generic heuristic, not a named malware family.
Why Avast gives it is not documented; the likely cause (not verified) is an unsigned PyInstaller bootloader that Avast has never
seen and, for the one-file exe, a program that unpacks files and starts a copy of itself. **This says nothing about the corporate antivirus or firewall, which was never available here:** it may allow
both files, only the zip, or neither. Before the real upload:

- Give IT the SHA-256 of the file (below) and ask for a scan or an allow-list entry (`docs/NOTE_FOR_IT.md` is a one-page Hebrew note for them). A code-signing certificate and a company name
  in the file properties are the usual fix for a reputation heuristic, and the program has neither.
- Test the copy that the upload really delivers (written by a browser, Explorer or a share), not the build output: a file that has
  already been allowed on the build PC passed there while a byte-identical fresh copy was stopped.
- The zip holds `.exe` and `.dll` files, which a mail or web gateway may block by itself; that is IT's call.

**A third form with no exe of ours (for a gate that holds `Manager-ist.exe`):** `dist\Manager-ist-embedded.zip`, made by
`uv run python packaging/make_embedded.py` (it needs the internet once, for python.org, and checks the SHA-256 of what it
downloads). Unzip it and open `Manager-ist.bat` (it starts `python\pythonw.exe app\main.py`; if `.bat` files are blocked, start
that command from a shortcut). It holds the program as plain `.py` files (`app\`, compiled once, so a start compiles nothing),
the official Python 3.12.10 "embeddable package" (`python\`) and the three libraries cut down to what the program loads
(`libs\`: 482 files, 41 MB, in a 28 MB zip, version 1.1.3). No Python needs to be installed. Every one of its 43 program files (`.exe`, `.dll`,
`.pyd`) carries a valid digital signature: 23 The Qt Company, 18 the Python Software Foundation, 2 Microsoft; nothing in it is
unsigned except our own Python text. The sockets, TLS, asyncio, bz2 and lzma parts of the Python package are removed
(`DROP_FROM_PYTHON`). Checked on the build PC (unzipped fresh, no Python on `PATH`): the self-test passes (9 checks), the window
shows after 0.5 s, one process, no TCP or UDP endpoint, the program folder and `%LOCALAPPDATA%` unchanged after a start and a
close. **Not verified:** any gate or antivirus other than the build PC's Avast (which let it run), Windows 10 on a clean
machine, and that a company's application control accepts a `python.exe` in a user folder. The Windows 10 1809 check of
the exe is not in this form (it runs only inside the exe), so an older Windows fails with Python's own message.

**What the program does, for IT** (read from the finished files, not from the source):

- It is PyInstaller 6.22 with its stock bootloader (the code sections of the bootloader are byte-identical to PyInstaller's own),
  no packer (no UPX), no console window, an `asInvoker` manifest (no elevation, no UAC prompt), Windows file properties in Hebrew
  with version 1.0.0, and no digital signature.
- No network code inside: the Python modules `socket`, `select`, `ssl`, `http`, `urllib.request`, `ftplib`, `smtplib`, `xmlrpc`,
  `email`, `asyncio`, `subprocess`, `multiprocessing` and the compression modules nothing reads are not in the files (312 Python
  modules are, and `packaging\build_check.py` fails the build if one comes back). A run of the folder form from a fresh unzipped
  copy, in an environment with no Python, owned no TCP or UDP endpoint; six runs of the one-file exe (an earlier build of the same
  kind) showed neither endpoints nor open socket handles. The Qt and Python DLLs and OpenSSL's
  `libcrypto` (used only for the password hash of the lock screen) still import Windows' socket functions or contain OpenSSL's
  own unused network code; nothing in the program calls it. The optional shared-folder probe uses ordinary Windows file calls and
  one share-settings query, only when you use it.
- It starts no program other than itself (the one-file exe starts a second instance of itself; the folder form starts none).
- It writes only the workspace folder you choose, `%LOCALAPPDATA%\Manager-ist` (the recent list and the theme) and, for the
  one-file exe, its `%TEMP%\_MEI...` folder. The folder form left nothing in `%TEMP%` and nothing in the program folder, and
  closed by itself when its window was closed.
- It does not touch the registry, `Program Files` or services. It reads no Python installation: all 98 modules that the folder
  form had loaded came from its own folder, `C:\Windows` and (on the build PC) Avast's own hooks.

**Files of this build** (the SHA-256 of what was tested; it is also in `dist\SHA256SUMS.txt`):

```
6377f342e29e26ac3e56d3735a964e3c8a804cf76dd99214e29ca1495dab57c3 *Manager-ist.exe
ae0505686b0f8d08d2b0bc02ef9783276ab47e6628566bc782b573e222737d3a *Manager-ist.zip
```

A rebuild gives other hashes (the build writes its time into the files); the release branch `release-1.0.0` holds exactly these two
files and their checksums.

## Verified status (what was actually run)

This table is about the 1.0.0 build (the checks of 1.1.0 are in "Version 1.1.0" above). All of it ran on one machine: Windows 11 Home x64, 16 GB (an Intel i5-11400H), 11 to 13 December 2026.

| Check | Result |
|---|---|
| `uv run pytest -q` (offscreen Qt) | 2647 tests collected; the whole suite ran on the final tree of 2026-12-13, pytest exited 0 and its progress output shows no failed, errored or skipped test |
| `uv run ruff check .` | clean |
| `dist\Manager-ist.exe` | one file, 25.3 MB (25,307,449 bytes), SHA-256 `6377f342e29e26ac3e56d3735a964e3c8a804cf76dd99214e29ca1495dab57c3`; it unpacks 100 files (60.0 MB) at every start; 87.8 MiB and 248 files before the old-hardware work, 26.4 MB and 105 files before the network code was taken out |
| `dist\Manager-ist.zip` | the folder form: 25.2 MB (25,161,793 bytes), SHA-256 `ae0505686b0f8d08d2b0bc02ef9783276ab47e6628566bc782b573e222737d3a`, one top folder `Manager-ist\`, 101 files |
| Bundle audit (`packaging\build_check.py`) | OK: 413 parts; Qt Windows plugin, SVG, SQLite, Excel library, Hebrew translation, icon set (48 icons) and all 30 modules of `manager_ist` are in; no test code, no database files, no ssl / tkinter, no socket / http / ftp / subprocess / multiprocessing module or extension, no packer, `asInvoker`, for the exe and for the folder form |
| `Manager-ist.exe --self-test` | passed, 9 checks: SQLite, rules (with the password hash), Qt and icons, Excel round trip, backup and reopen, main window painted in both themes, the probe's Win32 calls, every module of `manager_ist` imports, no network modules loaded. Run by `build.bat` on the exe and on the folder after unzipping it, and again on a fresh unzipped copy of the zip in an environment with no Python (`PATH` = System32 and Windows only; `where python` finds nothing): exit code 0 in 5 s |
| Without administrator rights | the test session was not elevated (Medium integrity), so tests, build, exe self-test and start-up all ran without them; creating a workspace in `C:\Program Files` or `C:\Windows` gives a Hebrew message and leaves nothing behind; a read-only database of the current version opens and a save gives a Hebrew message (an older read-only one cannot be upgraded and is refused with a message, leaving no copy) |
| Start-up to first window | folder form: 0.42, 0.44 and 0.69 s (a fresh unzipped copy of this build; 0.46 to 0.53 s on a scratch build of the same kind) and 0.38 s in the monitored run; one-file exe: 2.11 to 2.13 s over three runs of an earlier build of the same kind (a fresh copy of this exe is deleted by the Avast of the build PC at its first run, see above); polled by the window title in a temporary settings folder |
| Runtime of the folder form (fresh unzipped copy, environment without Python) | one process, no TCP or UDP endpoint owned, 98 loaded modules (29 from its folder, 67 from `C:\Windows`, 2 from Avast), 70 MB working set at the window, closed by the window's close message with exit code 0, afterwards 0 files in `%TEMP%`, `%LOCALAPPDATA%`, `%APPDATA%` and the user profile and the program folder unchanged. For the one-file exe, an earlier build of the same kind was monitored in six runs: no socket handle, no endpoint, two processes (the bootloader and its child), the `_MEI` folder created at 0.35 s and removed at close, 79.5 MB |
| Old-PC emulation (a CPU cap of 30 % of one core on two logical processors, on this Windows 11 PC; **not** a real old PC) | a fictional 76-task workspace, before and after the removal of the font-search stall (7 runs of each, interleaved): building the main window and drawing the dashboard and the tasks page took 3.0 to 3.6 s and now takes 1.3 to 1.9 s; unthrottled, 1.15 to 1.3 s and now 0.6 s, and the working set after the whole window flow fell from 180 MB to 122 MB. The cap does not slow the disk, the memory bus or the graphics, so it is a lower bound of how slow an old PC is |
| Dark theme in the exe | the exe started in the remembered dark theme (dark window and title bar); the theme button of the launcher was clicked in the real exe through UI Automation: window and title bar switched to dark and back and the choice was saved (to a temporary settings folder). The main window of the exe is painted in both themes by `--self-test`. Looked at on this PC only (Windows 11); checked on an earlier build and not repeated on this one |
| Name of the exe | Windows shows the Hebrew product name in the file properties and `Manager-ist.exe` as the original file name; the launcher window title is "מנהל-יסט"; a copy renamed to `מנהל-יסט.exe` also ran and passed its self-test (checked on the previous build; the file name does not matter to the program) |
| Stage 1.0: shared-folder probe | Covered by its own tests (some inject Win32 error codes instead of using a real server). Run by hand on this PC against local NTFS folders only, one non-elevated account: a hardened layout made with built-in groups, a plain Modify folder and a folder with an explicit deny. The permission lines of `docs/PROBE_FOR_IT.md` ran without error on empty throw-away folders (nothing was written inside them). The finished exe was run once with `--probe` (suites 1, 2 and 4) on empty throw-away local folders: exit code 1 (the expected "board not hardened" of a plain folder), a Hebrew report written to `--out`, both folders empty afterwards; a wrong suite number and a missing `--out` folder gave exit code 2. NOT run: a real file server, share-level permissions, a second Windows account, two real PCs, a real cable pull, Windows 10; Ctrl+C in a console (emulated with an interrupt only); the probe dialog was not clicked in the finished exe (tested offscreen) |

**Not verified:** the shared-folder probe against a real file server, a second Windows account, two real PCs and a real cable pull (none was
available), and the exact claims of `docs/PROBE_FOR_IT.md` that need them (stated there), the upgrade of an older workspace and its notice, the "+" button of the enterer, the steps with their documents and folders in the task dialog, and the engineering project (the stages a new task starts with, "התאמת שלבים", the "?" explanations, the folders group, the menu of the right mouse button and the removal questions), in the finished exe (they were tested with real widgets offscreen and on databases made by the previous code, not clicked in the exe); the one-time copy before an upgrade runs on the GUI thread and was not measured on a large database or a network folder; Windows 10 on a clean machine, a managed computer's own rules (software allow-lists, a blocked or read-only `%TEMP%`, SmartScreen or antivirus on an unsigned exe), native file dialogs (tests replace them), opening the exported
files in real Microsoft Excel, high-DPI scaling, a really unreachable network share, emoji rendering. The tests drive real Qt widgets without a display; a person has not yet clicked
through the finished exe. The new people prompt ("אחר..." and the "+" button), the folder question, the "בחירה ▼" button, the step lists with their documents and folders (add, open, remove after a question, reorder from the menu, save and reload) and the settings password lock screen were tested with real widgets offscreen (the question boxes and the native pickers are replaced by test doubles, the text box itself is tested for real) but not clicked in the finished exe.

**Not verified in version 1.0.0 (nobody had the machine for it):** a real old PC (the old-hardware work was only emulated with a CPU
cap, never "tested on an old PC"), Windows 10 of any build, 4 GB of RAM (only a memory cap was tried in earlier stages), a corporate
antivirus, firewall, allow-list or AppLocker rule (a blocked or read-only `%TEMP%` stops the one-file exe; the folder form does not
need it), Microsoft Defender (it was switched off on the build PC: no scan result exists; nothing was uploaded to any online
scanner), a real file server, OneDrive and very long paths, a remote desktop or virtual machine without a graphics adapter (Qt draws
with its raster engine and the 20 MB software-OpenGL DLL was left out, but it was not run without a GPU), the Hebrew box of a too old
Windows on a real old Windows (the decision was tested with faked build numbers), and a person clicking through the finished files.

## Run, test, build (developer machine)

Everything goes through [uv](https://docs.astral.sh/uv/). On this machine TLS only works with `UV_SYSTEM_CERTS=1`.

```
run.bat                          run from source
uv run pytest -q                 the test suite (offscreen Qt)
uv run ruff check .              lint (must stay clean)
build.bat                        tests + one-file exe + folder form + bundle audit + self-test of the exe and of the unzipped folder
                                 ->  dist\Manager-ist.exe, dist\Manager-ist.zip, dist\SHA256SUMS.txt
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
manager_ist/cycles.py          recurring tasks: the next date of a cycle, "כל 2 חודשים" (no Qt)
manager_ist/today.py           the "tasks for today" list: which tasks, once a day, "me" (no Qt)
manager_ist/db.py              SQLite schema and connection
manager_ist/repo.py            all reads and writes; Hebrew UserError messages
manager_ist/workspace.py       workspace folder, backups, recents, path warnings
manager_ist/excel.py           workbook export / import (no Qt)
manager_ist/assignment_text.py the plain Hebrew text of "הכנת הודעה להעתקה", ready to copy and paste (no Qt)
manager_ist/report.py          the personal report: a person's open tasks, their order, the Excel file (no Qt)
manager_ist/catalog.py         the guide of a task type: stages, folders and their explanations (no Qt)
manager_ist/folders.py         the numbered folders of a task, their explanation files, reading an existing project folder (no Qt)
manager_ist/formats.py         the formats library next to workspace.db and the .docx writer of its starter files (no Qt)
manager_ist/step_formats.py    the files and folders attached to the steps of a task type, copied into the formats library (no Qt)
manager_ist/winfile.py         Win32 file calls for the probe (ctypes, worker threads only)
manager_ist/probe.py           the four probe suites and the Hebrew report (no Qt)
manager_ist/selftest.py        what the exe checks about itself
manager_ist/ui/                Qt screens (one module per screen or toolkit part; probe_dialog.py is the probe dialog,
                               steps_editor.py the steps of the task dialog, stage_picker.py "התאמת שלבים" (the guide and the
                               suggested steps of a type), settings_steps.py the settings section of the default steps and their
                               formats, type_folders.py the question "ליצור תיקייה בנושא זה עם הפורמטים והדוגמאות המוכנים?",
                               folders_dialog.py the preview before the folders of a task are made, person_report.py the personal report,
                               settings_ranks.py the ranks of the task givers)
tests/                         pytest; tests/ui needs no display
tools/make_demo_workspace.py   developer tool, not part of the program
tools/make_app_icon.py         developer tool: rebuilds resources/app.ico from packaging/app_icon_source.png
packaging/                     PyInstaller spec (the exe and the folder), bundle audit, version resource, the old-Windows hook, licenses
```

## Restoring a backup

A backup is a complete database file in `<workspace>\backups\workspace-YYYYMMDD-HHMMSS.db`. To use one, press "שחזור
מגיבוי..." on the first screen, choose the backup file (the dialog starts in the `backups` folder of the last workspace),
check what the window says about it (name, number of tasks, date, and the schema version if it is older) and choose the
parent folder and the name of the NEW workspace. The program makes a copy there and opens it. The backup, and the workspace it
came from, are not changed, and the program never replaces a database by itself. A damaged file, a file of another
program and a backup made by a newer version of the program are refused with an explanation. A restored workspace has
no Excel workbook until "רענון חוברת העבודה" is pressed.

## A message to copy, for handing a task over

Right mouse button on a task (or tasks) in the task list > "הכנת הודעה להעתקה..." (and the button of the "today" window). The
program builds a short, plain Hebrew text — greeting, the task's title, its steps numbered, who gave it, its due date and a
closing — and shows it in a read-only box with "העתקה ללוח" (copies the text to the clipboard) and "סגירה". A fact the task
does not have (no steps, no issuer, no due date) is left out. Several tasks share one greeting and closing, separated by a
rule line; the "today" window lists the tasks due today or overdue, then the other important ones. **The program writes no
file, opens nothing and sends nothing**: paste the text yourself wherever it is needed (a chat, a mail program, anywhere
else). Before version 1.1.3 this was a draft message saved as an `.eml` file for Outlook to open; it was removed because the
owner suspected, after the import gate rejected 1.1.0 and 1.1.1, that this was the feature a corporate scanner was reacting
to (see "Version 1.1.3" below).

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
- **Open points of the independent review of version 1.1.0 (not changed, the owner decides):** the rank of a task giver is set with a
  number box in the settings, not by dragging (dragging exists only in a person's report); an automatic step makes its folder
  after one combined question with a preview, not "by itself"; the default order of a personal report is the due date, then
  the priority, then the rank; the organisational tree and the codes only filter what is shown (the branch heads of different
  top units are not separated from each other, a successful login resets the lock-out count, and the recovery key cannot be
  changed); moving a recurring task to the next cycle keeps its steps ticked, and marking a recurring task done ends the series
  without a warning; copying a format or a folder from a slow share blocks the window until it ends (no progress, no cancel);
  restoring a backup does not bring back the files of the formats (they are not in the backup: copy the `פורמטים` folder
  from the original workspace); an Excel import drops the old columns of notes, project and receive date and a completion
  date on a status that is not "done"; a cell longer than 32,767 characters is cut when a workbook is written; a title or
  path with a lone surrogate character gives a raw error; two copies of the program on one workspace are not prevented.
  `Repo.set_type_steps` is kept only because the tests use it as a short way to set steps.
- **Updates of a task (version 1.1.1):** they are not in the Excel export, the import, the workspace workbook, the assignment text, the task table
  or the today window; an update of a step that was removed stays with its title and cannot be moved back to "the whole task"; a step whose
  name is emptied is dropped on save without asking (its updates stay); the list of updates is about one and a half rows high on the
  smallest window; two copies of the program on one workspace are not prevented.
- The pictures in `docs/screenshots` are from before version 1.1.0 and do not show the tab "עדכונים".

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
- No code signing and no company name in the file properties: Windows SmartScreen may show a warning on the first start of a
  downloaded file, and an antivirus that judges unknown files by reputation may stop the one-file exe (see "Version 1.0.0"). A
  signing certificate would be the usual fix; the program has none.
- An `.xlsx` file whose parts are compressed with bzip2 or lzma (Excel and openpyxl always use deflate) is reported as unreadable
  with a Hebrew message: those two compression modules are not in the program, so that no unused code stays in it.
- A text that holds a symbol that Segoe UI lacks (an emoji, a Chinese name) makes Windows search every installed font the first time
  it is drawn: about 0.7 s and 58 MB once per run on the build PC, longer on a slow one. The program's own texts hold no such symbol.
