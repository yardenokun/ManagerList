# מנהל-יסט (Manager-ist) - Phase 2 plan: shared team board, import, templates, Word documents

Requirements: `docs/PHASE2_SPEC.md` (the owner's words; they win over this plan). Rules: `CLAUDE.md`. Design: `docs/DESIGN.md`.
Written 2026-12-11 from that day's diagnosis of the existing code, research on SMB / NTFS / Word, and a design that was
attacked by five independent reviews. **Only stage 1.0 is approved.** Every other stage is a proposal: it is built only
after the owner approves it, one stage at a time, and each stage ends with an exe and a stop for approval.

Evidence labels used here, as in the source material: *verified locally* = run on the developer PC (Windows 11 Home, one
non-elevated account, local NTFS or loopback SMB; no real file server, no second Windows account, no clean Windows 10/11);
*reasoning* = reasoning or Microsoft documentation, not measured; *unverified* = needs a real server, a second real account
or a clean machine, and nobody has done it. Acceptance items are reported as עבר, נכשל, נבדק חלקית or לא נבדק, with the reason.

## 1. Status of the stages

Sizes are estimates of new and changed production lines (reasoning). Whole plan: about +85 percent of today's code
(8,908 production lines at the time of the plan); through stage 1.6 about +55-60 percent.

| Stage | Deliverable | Lines | Status |
|---|---|---|---|
| **1.0** | Shared-folder probe: dialog "בדיקת תיקייה משותפת" and `--probe`; Hebrew report for IT; no data change | 600-800 planned; about 1,650 delivered (`winfile.py` about 280, `probe.py` about 980, `ui/probe_dialog.py` about 390) | **APPROVED 2026-12-11, in progress; verification pending** |
| 1.1 | Partial refresh in the existing app (search and save do not freeze at 50,000 tasks) | ~350 | NOT approved |
| 1.2 | Board kernel: format, merge, cache, conversion of a COPY of a workspace, read-only view, backup export | ~1,000 | NOT approved |
| 1.3 | Local board with confirmed saves, outbox, retry, crash recovery | 900-1,100 | NOT approved |
| 1.4 | Board on the server: open by UNC, poll, view and edit modes, IT recipe (one editor in use) | ~750 | NOT approved |
| 1.5 | Concurrent editing: conflict detection and resolution | ~600 | NOT approved |
| 1.6 | Operations: board check, tested restore, manual Excel table, optional edit password, document access | 700-900 | NOT approved |
| 1.7 | Only if measurements demand it: roll-ups, shard roll-over, automatic table | ~500 | NOT approved (conditional) |
| 2.1 | Import from Excel, CSV and JSON with stable ids, preview and diff | ~700 | NOT approved |
| 2.2 | Assignment and type chosen separately, sub-tasks | ~350 | NOT approved |
| 2.3 | Templates, folders and documents on creation, checklist with a readable CSV copy | ~1,000 | NOT approved as a stage; its folders-and-documents part was built early at the owner's request on 2026-12-12 (see below the stage text) |
| 3.1 | Word documents from DOCX templates | ~450 | NOT approved |

The integrated plan also names an optional stage 4.1 (a banner "someone else is editing this task", ~120 lines). It is
recommended to leave it out until the owner asks for it; it is not a stage of this plan.

## 2. The stages

Every stage ends with a built exe and the uniform exit checks: ruff clean, full pytest, `build.bat`, exe `--self-test`, one
scripted run of the built exe on the dev PC. Results are split into three lists: what was checked on the built exe locally,
what a human must check on the real server, and what a human must check on a clean Windows 10/11 machine (always לא נבדק
until a person does it). The "exe check" items below are the planned acceptance checks, not results.

**1.0 Shared-folder probe.** The existing program plus one dialog "בדיקת תיקייה משותפת" and the same suites as
`Manager-ist.exe --probe <folder>`. It writes small test files into the folder the user picks and produces a Hebrew report
(per-check result, a decision section with the go / no-go matrix of that run, "לא נבדק" where a check could not run) that can be saved and sent to IT. The dialog
says before running: "הבדיקה כותבת קבצי בדיקה קטנים בתיקייה שבחרת". No workspace data is touched, no format is committed to,
no dependency is added. Suite 1 (board-like folder with the intended permissions): identity and canonical UNC path, read and
listing, a no-side-effect write probe against a real create, create + write + flush + close + byte-exact read-back under the
final name, then attempts to re-open for write, append, delete, change permissions or owner, rename, same-name create, owner
SID of the created file, a sub-folder, share flags and Offline Files mode; it writes only into `_probe\<host>-<user>\` (made when
missing, and only after the dry run passed) and only reads in `log\` when that exists. The delete test is a real delete of a spare
file, tried only when every other change was refused. An account whose folder ACL grants Full control (a member of the board-admins group, the backup
account, the server's Administrators if added back; local elevation does not matter against a server; reasoning, not yet
measured) fails the hardening check by design, so suite 1 is run from editor accounts.
Suite 2 (separate scratch folder with Modify): 2,000 small files created and timed, listings of 500 and 2,000 names (the first one after
creating the files and a repeated one; not a true cold start, which needs a fresh logon or a second PC), 200 files read with 1 and 8 threads. Suite 3 (two PCs and a scratch folder, no clock comparison): a ping-pong of new
files and folders, giving p50, p95 and max visibility. Suite 4 (scratch folder): one small flushed file per second, logging
every error with its Win32 code, for a cable-pull drill. The Windows file layer (`manager_ist/winfile.py`) is reused by 1.3-1.6.
The exe has no console: the command line is run as `start /wait "" Manager-ist.exe --probe ... --out <file>` and its exit code read
(0 no check failed, 1 a check failed, 2 usage error, 3 the report could not be written to `--out`).
*Exe check (planned):* the report shows the UNC form for a mapped drive; as editor, viewer, no-access and wrong-server
accounts each gets its own Hebrew result; suites 2-4 produce their numbers; cable pulled for 20 seconds while suite 4 runs (from the
dialog), the window stays responsive and every confirmed file is there after reconnect (extra files that landed but were reported
failed are expected; without an observed disturbance suite 4 says it did not test the disconnect). **Proposed** (not yet confirmed by IT or the owner) go / no-go: GO with layout A if an
editor can create + write + flush + read back and re-open, delete, rename and WRITE_DAC are denied for the creator (the probe
touches only files it made, so a second editor's access is tried by hand in Explorer) and OWNER RIGHTS is honoured; GO with layout C and the banner "הלוח לא מוקשח" if only plain Modify exists;
repeated listing of 2,000 names at most 1 s; 200 files with 8 threads at most 10 s; p95 one-way visibility at most 30 s (else
shorten the poll or re-plan against the 5-minute target); STOP and re-plan if creating under a final name is denied or flush
is not honoured (the probe cannot measure the flush: a question for IT). Needs from IT: a board-like test folder, a scratch folder, two PCs, an editor, a second editor, a viewer and a
no-access account. Handed over with `docs/PROBE_FOR_IT.md`. Status: in progress, **not yet run against a real server**.

**1.1 Partial refresh.** `data_changed` carries the changed task ids; an edit patches only those rows; search no longer
reloads 50,000 rows; an open settings cell edit survives a refresh. Helps workspaces today and is required before a poll can
apply foreign rows without freezing the window. *Exe check:* demo workspace with 50,000 tasks, no pause above about 0.3 s
while typing in search; edit and save one task redraws only its row; mark done, archive and bulk done keep the counters equal
to a fresh reload.

**1.2 Board kernel.** `docs/BOARD_FORMAT.md` first (the format cannot change once real data exists, so a second reviewer
reads it), then merge, cache, a converter that turns a COPY of a workspace into a new empty board folder, a read-only board
view and "ייצוא גיבוי לוח". The owner's workspace is never modified. *Exe check:* convert a copy outside OneDrive, report shows
equal counts and "כל המשימות זהות", source hash unchanged before and after; compare 20 tasks by eye; delete `cache.db` and
reopen, same state digest; export a backup, restore into a scratch folder, same digest; OneDrive target gives the sync
warning; the previous exe refuses the folder; a converter killed midway leaves no `board.csv`. Needs D2 and D3.

**1.3 Local write path.** Boards on a local folder can be edited: every save adds one new small CSV file, confirmed by the
protocol, retried and never duplicated, with close and crash behaviour (outbox, `BoardRepo`). *Exe check:* each save adds
exactly one valid file; close and reopen keep the edit; save then close immediately shows the pending count and the change is
sent once; ending the process during a 2,000-task batch loses and duplicates nothing; a second window is refused; a read-only
folder keeps the entry and shows a banner; a full disk keeps the dialog open with a Hebrew error.

**1.4 Shared board on the server.** Open by UNC, poll about every 60 seconds, view and edit modes decided by the real
permissions, durable saves, `docs/IT_RECIPE.md` with the exact icacls lines; a stale same-task save is blocked and the draft
kept (no merge screen yet, so only one editor is in use until 1.5). Needs a GO from stage 1.0. *Exe check:* IT applies the
recipe; PC2 as viewer sees the board read-only and a task saved on PC1 appears within 5 minutes (stopwatch, ten times, write
down the maximum); cable pulled during a save ten times leaves exactly one valid file for that save; `tools/fault_drill.py`
(reported נבדק חלקית: injected faults, not a real cable pull); from Explorer an editor cannot delete, rename or overwrite others'
files; a user removed from the editors group gets the Hebrew "השמירה נדחתה" after logging on again; stopped server, missing
folder, no access and too-new format each have their own message.

**1.5 Concurrent editing.** Unrelated edits merge; a stale or racing save of the same task is detected and shown as the draft
beside the latest version; nothing is overwritten silently. Only after this stage may more people join the editors. *Exe check:*
two PCs on different tasks keep both; same task, different fields offers one "merge and save" button; same field needs an
explicit choice; a true race repeated 20 times flags the field on both PCs and loses nothing (history checked); offline edit
becomes a blocked entry and opens the conflict view; a pending decision survives close and reopen.

**1.6 Operations.** "בדיקת לוח" (verify), tested backup restore, an epoch for deliberate restores, a manual "עדכן טבלה
משותפת" button producing `published\tasks.csv` for Excel, the optional edit password (only if D4 chose it), and document
access: "אין לך גישה למסמך" next to a linked file the current user cannot open, with separate messages for missing file and
unavailable server. Needs the on-demand-inspection rule change. *Exe check:* a tampered file is flagged and ignored; restore
gives the same digest; the table opens in Excel by double-click; the document messages for a user without permission, a
deleted file and a stopped server; a mapped-drive link opens on a PC where the share has another drive letter.

**1.7 Conditional scale features.** Built only if stage 1.0 or the pilot shows the need: warm listing of the pilot's file count
over 1 s, projected 12-month cold start over about 60 s, or more than 20,000 files. Nothing in 1.2-1.6 depends on it.

**2.1 Import.** Excel, CSV and JSON with stable ids, mandatory source, preview, per-field diff, ambiguous attribution asked,
`docs/IMPORT_FORMAT.md` and three sample files. Importing the same file twice creates nothing the second time. Reverses the
earlier "import never updates existing tasks" (announced first). *Exe check:* sample CSV with one ambiguous person and one
missing project; same file again says "ללא שינוי"; changed rows list proposed updates; xlsx and JSON give identical results; a
50,000-row xlsx keeps the window responsive.

**2.2 Assignment and type.** The create dialog asks separately: standalone / under a subject or project / sub-task, and type
(regular, project management, experiment, owner-defined). Cycles are refused, and a concurrently made cycle shows a decision
screen. *Exe check:* the three assignments, a refused cycle, changing type without changing assignment.

**2.3 Templates and checklists.** A type can suggest a template that creates folders, starting documents and checklist items
after a preview; partial creation, alternative destinations, per-item results, retry that never overwrites or duplicates;
the experiment checklist is kept as a CSV in the experiment folder. Demo kit: three sample projects. *Exe check:* preview tree
and partial selection, a read-only target folder reports what failed and the retry creates only that, checklist ticks reach
`checklist.csv`, a duplicated template is visible on another PC within 5 minutes.

*Built early (2026-12-12, the owner asked for it directly):* the creation of folders on a task with a preview, a numbered
folder per step, an explanation file "הסבר על השלב.txt" and copies of ready formats from a formats folder next to the
workspace database (`folders.py`, `formats.py`, `ui/folders_dialog.py`; `docs/DESIGN.md` section 10). It never overwrites and a
second save makes only what is missing. Not built from this stage: the checklist and its CSV, templates chosen per type and
edited in the program, alternative destinations, the demo kit. Not verified on a real server.

**3.1 Word documents.** Fields written as `{{field}}` in the body, tables, headers, footers and text boxes are filled from the
task by a standard-library filler (no new dependency; a prototype was verified locally with Word 16 as the oracle on the dev
PC); new templates are added from the program. Loops, repeating rows and images would need a library and the owner's
approval. *Exe check:* the
owner's real template, a filled file in the right folder and linked, an unknown marker reported, never overwriting, and whether
Word opens the file in Protected View on the real path form (not verified).

## 3. Architecture (stages 1.2 onward; nothing of it is built yet)

**Constraints.** Each user has an exe on their own Windows 10/11 PC and ordinary rights; the work is on an internal network
with no internet; folder permissions on the existing file server differ per user; no host PC, no background service of ours, no
administrator rights. Under these, no program can serialize a read-modify-write across PCs: the only atomic primitive on an
ordinary file share is creating a file.

**Immutable change files.** Every confirmed save is ONE new small CSV file, created once under a name derived from its
content (create-new, never replace), after which nobody, neither the program nor a person, opens it for writing. The data
lives in `log\0001\`; `board.csv` carries the board identity; `published\tasks.csv` is a derived table for reading in Excel
and is never read back; `config\` (edit password, only if D4 chose it), `templates\`, `_probe\` complete the folder.

**Private cache and durable outbox.** Each PC reads all change files and merges them (order-independent, no clock and no
counter as input) into a private SQLite cache under `%LOCALAPPDATA%\Manager-ist\boards\<board id>\`, rebuildable at any time.
A save that is not yet confirmed sits in a durable local outbox that a cache rebuild never touches, and is re-sent without
duplicating (same bytes, same name). "נשמר בשרת" appears only after create, write, flush, close, a fresh read-back of identical
valid bytes and application to the local cache. Refresh is a poll about every 60 seconds plus the refresh button; no
change-notification API is used.

**What the design can guarantee and what it cannot.** The design is meant to guarantee (so far checked only on local models,
simulations and loopback tests, never on a real server, and none of it is built yet): two saves never share a file; a same-task
concurrent edit is never silently overwritten (both values are kept and flagged until a person decides); PCs holding the same
files show the same state; a partial or edited file is never applied; a retry never duplicates. The merge rules were run in a
local simulation of 7,000 randomized histories with 4-6 writers, failed publishes, late-completing torn files and cloned writer
ids: no hidden conflict, lost value or duplicate, plus about 66,000 runs in earlier steps. That is a model of the rules, not a
file server. Durability after the server acknowledged a flush, the 5-minute visibility, permission enforcement outside the
program and the restore of a backup depend on the server and IT and are unverified. Under plain Modify any editor can delete or
overwrite files outside the program; the program would detect and report, it cannot prevent.

**Permissions.** Windows ACLs on the share decide who may write; the program only discovers the result (a directory-handle
dry run, then the real create decides) and opens view or edit mode; a password can never create a permission. Recommended
layout A: editors may add files and folders to `log\` but cannot re-open, change, delete or rename them (an OWNER RIGHTS entry
is mandatory, otherwise the creator can rewrite his own file's permissions); layout C (plain group Modify) works but is shown
as "הלוח לא מוקשח". Verified locally only with emulated principals on local NTFS in one logon; share-level permissions,
access-based enumeration, NAS and Samba are unverified.

**Rejected.** A shared SQLite file or one shared Excel file (forbidden by the requirements, and Excel loses edits); lock files
(several simultaneous owners in 113 of 120 local runs); logs appended to an existing file (need unusual permissions, and removing
an editor from the group does not take away the right to append to files he already created); a small LAN server (host PC and
service are forbidden). Cloud-synced folders are not supported in this version: no real save confirmation, no Windows
permissions deciding who writes, no 5-minute promise, on-demand placeholders fail offline. The format is meant to tolerate them
later in a personal mode; that was not tested.

## 4. Decisions and open questions

| Id | Question | Status and recommendation |
|---|---|---|
| D1 | Approve stage 1.0 and the CLAUDE.md wording changes it needs; name an IT contact | **Approved for stage 1.0 on 2026-12-11**: the owner answered "כן, תתחיל בשלב 1.0" to the question that included the CLAUDE.md wording change. The IT contact is **still open**. |
| D2 | Keep personal workspaces as today with the board as a new folder kind (a copy of a workspace can be converted), or convert everything | **OPEN.** Recommended: keep workspaces. Converting would touch the owner's real data and rewrite about 1,400 data-path tests for a benefit a single user does not need. Needed before 1.2. |
| D3 | Accept five differences of a board: (1) random task code like `K7QF3-M2XPA` instead of a running number, old number kept as "מספר קודם"; (2) archive only, no deletion; (3) for steps, participants, lists and settings one value wins on a clash and history keeps the other, the conflict screen is for task fields only; (4) no settings password on boards; (5) no automatic backup on close, a "ייצוא גיבוי לוח" button and a manual shared-table button | **OPEN.** Recommended: accept all five (hard to reverse once data exists and codes are quoted in documents). Needed before 1.2. |
| D4 | Edit password and board administrator | **OPEN.** Recommended (a): no shared password; edit mode needs a passed write probe and a per-session "מצב עריכה" toggle. If a password is wanted, (b), it only guards against accidents and its hash sits where viewers cannot read it. Name one board administrator. Needed before 1.4. |
| Load | Editors, tasks, saves per day, years of history | **OPEN.** The plan assumes 20 editors, 50,000 tasks, 25 saves per editor per day (about 125,000 files a year) and several years. Far higher real numbers would re-make the file-per-save structure. |

Technical checks that Claude does are not decisions; real-server checks are listed in section 7.

## 5. Marked assumptions (reversible; tell the owner to change any)

A1 the shared Excel/CSV table is read-only, outside changes return through the controlled import (from the owner's text).
A2 LAN file server only, no cloud. A3 two storage kinds (D2). A4 the load numbers of section 4. A5 the board task code is the
first 10 characters of a random id (costly to reverse once quoted). A6 "changed since I opened it" means the task's own fields
plus the steps and participants my edit touches. A7 an ordinary save of a task with an open conflict flag is allowed and keeps
the flag. A8 poll 60 s plus jitter, backoff 5/15/60 s, constants tuned after stage 1.0. A9 one window per user per board. A10 the
one-file exe stays although it unpacks about 57 MiB (100 files) into `%TEMP%` on every start (48 leftover folders, 4.3 GB seen on the dev
PC, with an older and larger build); the portable folder, built from the same spec as `dist\Manager-ist.zip` since 1.0.0, is the
fallback and starts about four times faster (README, "Version 1.0.0"). A11 in stage 1.4 only one person is an editor. A12 the go / no-go thresholds of stage
1.0 are proposals for IT. A13 edit mode returns to view mode only manually. A14 Excel on user PCs uses a comma as list separator;
files are UTF-8 with BOM; import also reads cp1255, `;` and tab (to verify on real PCs). A15 nothing is hard-deleted; privacy
erasure is an admin procedure outside the program. A16 `%LOCALAPPDATA%` is a persistent fixed local drive. A17 the shared table
may lag and is never an input. A18 lists, people, steps, participants and settings merge silently with history kept (D3).
A19 any editor may edit types and templates. A20 no autosave of an open dialog at first (typed text is lost on a crash, as
today). A21 minimum Windows 10 build 1809 (a Qt 6.8 requirement per its documentation). A22 earlier owner decisions not named
among the amendments of section 7 stay.

## 6. Requirements that cannot be met literally (blocker -> proposal)

| Requirement | Blocker | Proposal |
|---|---|---|
| No overwrite at all of the same task at the same moment | No host or service, so no arbiter across PCs; locks gave several owners | Detect, keep both values, a person decides; never silent |
| Update within 5 minutes, guaranteed | Depends on SMB client caches (about 20 s per documentation), not measurable on loopback | Poll about every minute, "לא מעודכן מאז HH:MM" when a poll fails; stage 1.0 measures it |
| Edit password that prevents writing | Anyone with write permission can write files without the program | Windows permissions enforce; the password is at most an accident guard |
| Short running task number | No central counter without a server | Random code; converted tasks keep the old number |
| Save confirmation immune to a server fault | Below what the program can see | Precise definition of "נשמר בשרת", copy of every applied file, re-send button, restore depends on IT backup |
| Shared Excel table that updates by itself | Many PCs race for a file Excel may hold open | Manual button with an as-of time; automatic only if measurements justify it (1.7) |
| Editing the table in Excel and saving back | Undecided and unsafe | Read-only table; changes return through import |
| Board in a cloud-synced folder | No internet; sync clients give no confirmation, ACL enforcement or 5-minute promise | Not in this version; warning if a board sits in a sync folder |
| Word templates with loops or images | Need a new library | `{{field}}` markers only; library only with approval |
| Deterministic real-server tests of "cut during save" | The window is milliseconds | `tools/fault_drill.py` with injected faults plus at least 30 cable pulls, reported נבדק חלקית |
| Acceptance on clean Windows 10/11, real server, second account | Not available to the developer | Everything is לא נבדק until a person runs it |

## 7. Rule amendments and what must be verified on a real server

**Done with D1 (in `CLAUDE.md` now):** the header "local-first, LAN-only (no internet)"; the "Phase 1 only" sentence replaced by
this plan and its stage-by-stage rule; rule 4 now "no internet, telemetry, auto-update or AI, and no sockets of our own; the file
server only through ordinary Windows file calls"; rule 2 now has a board sentence (change files are the source of truth, SQLite
a rebuildable cache and outbox, change files never modified or deleted). The self-test check that no network module is loaded
stays. `docs/DESIGN.md` line 16 and the README sentence "no network code is included" were reworded in stage 1.0 because they
would be false once the probe exists (the integrated plan had scheduled them before 1.4). The module budget of DESIGN
section 0 is exceeded; it is noted there, not edited.

**Still to approve:** before 1.3: rule 3 allows a periodic refresh worker that returns parsed batches (only the GUI thread
writes to SQLite, whole files per transaction), rule 5 allows a demo board tool, rule 8 allows ctypes for Win32 file calls
in the worker layer (stage 1.0 already uses ctypes, which is standard library, no new dependency), DESIGN module budget raised.
Before 1.2: `docs/BOARD_FORMAT.md`. Before 1.4: DESIGN and workspace path warnings inverted for boards, new DESIGN sections,
`docs/IT_RECIPE.md`, README lines about local-only data and SQLite on a network drive, the launcher footer and the test that
asserts it (it stays unchanged in 1.0-1.3). Before 1.6: linked resources may be inspected on demand in a worker, and started
only on a click. Before 2.1: import may propose updates (never silently). Listed without a date: the status vocabulary in rule 6
and the longer rule 2 sentence "opening or viewing a board writes nothing to the share".

**Must be verified on the real server (all unverified):** permissions with real accounts (create as editor, denied as viewer and
no-access, whether CREATOR OWNER and OWNER RIGHTS are honoured, especially on NAS and Samba, V1-V2); visibility latency of new
files and folders between two PCs and whether a read-back is served from the client cache (V3); listing and read cost at 500, 2,000
and 20,000 files with antivirus active (V4); failure codes and block times for a cable pull, Wi-Fi off, folder deleted, rights
revoked, sleep and resume, and whether a stalled write completes late (V5); durability: flush honoured, battery-backed cache,
restore from backup (V6); antivirus, EDR, FSRM screens, AppLocker or WDAC for the exe unpacking into `%TEMP%`, SmartScreen (V7);
Excel on user PCs: list separator, Hebrew CSV encoding, file locks (V8); identity: other credentials, local-account PCs, group
change delay (V9); Windows 10 versus 11 clients, SMB signing, build 1809, long paths, Hebrew names (V10); mapped drive versus
UNC and DFS paths (V11); access-based enumeration (V12); real two-PC races (V13); outbox durability on power loss (V14); Word
Protected View per path form (V16); clean Windows 10 and 11 acceptance (V17); ordering of file visibility (V18); whether the
probe's owner, share-flag and Offline Files reading matches what IT believes (V19). V15 is the load numbers (the owner's).

## 8. The task field "מזין המשימה" (enterer)

Added to the existing program in commit `6e4e2c4` (workspace schema version 2): an optional person chosen from the people list,
separate from the issuer ("נותן המשימה") and the responsible ("אחראי משימה"), never filled in automatically. It must also appear
in the board records next to `issuer` (1.2), the import columns (2.1), the Word fields (3.1) and the filter and conflict screens.
It is kept separate from who actually wrote a change (the Windows account), which the board history records. Whether a board
should fill it by default with the logged-on user is a decision for stage 1.2.
