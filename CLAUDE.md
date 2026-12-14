# מנהל-יסט (Manager-ist) — working conventions

Small, local-first, LAN-only (no internet), **Hebrew-only RTL** Windows desktop app for GENERAL task and project management
(not only research), PySide6 + SQLite, shipped as one `Manager-ist.exe` and also, from the same build, as a folder in `Manager-ist.zip` (DESIGN section 2: a one-file
exe is stopped by antivirus heuristics and starts slowly; the owner decides which to use). Its name for users is **מנהל-יסט**
(`manager_ist.APP_NAME`). This is a **clean restart**: the first implementation is archived (git tag `legacy-v1`, reference
copy in `..\TheTaskManager_legacy_v1`). Requirements: `docs/PHASE1_SPEC.md` (the user's words win). Design/contract:
`docs/DESIGN.md`. **Phase 1 is closed. The next phase (shared team board, import, templates, Word documents) is
`docs/PHASE2_PLAN.md`, from the owner's requirements in `docs/PHASE2_SPEC.md`: implement ONE STAGE AT A TIME and stop
and wait for the user's approval after each stage. Approved so far: stage 1.0 (the shared-folder probe) only; in addition,
on 2026-12-12 the owner asked directly for the creation of project and step folders with explanation files and ready formats
(a part of stage 2.3: no checklist, per-type templates or alternative destinations) and for an Excel task-list template,
which are built; on 2026-12-13 the owner asked directly for the list in `docs/OWNER_REQUESTS.md` (task form, recurring tasks, step dates, type builder with suggested steps and formats, issuer rank and personal report, deletions, today window, Outlook drafts, backup restore, a local organisational tree with codes) and approved all of it at once; on 2026-12-14 the owner asked directly for a journal of dated updates per task and per step (the tab "עדכונים", schema 7, version 1.1.1), and then (after the import gate rejected 1.1.0 and 1.1.1) for a version 1.1.2 in which **the program opens no file, only folders** (the Outlook draft is saved where the user chooses; a ready format is shown in its folder); on 2026-12-15 the owner, still suspecting the import-gate rejection, asked to remove the Outlook draft feature entirely (not only stop it opening) and replace it with a plain Hebrew text in a dialog that the user copies himself, matching the owner's own template — version 1.1.3, `manager_ist/assignment_text.py` + `ui/assignment_dialog.py` (`mailing.py`/`ui/mail_ui.py` deleted); the shared board and the Word documents (stage 3.1) are not started.**

## Commands (always through uv)
- `set UV_SYSTEM_CERTS=1` (pip/uv TLS fails on this machine without it) and `set PYTHONUTF8=1`
- `uv run pytest -q` (offscreen Qt; use a shell `timeout`) / `uv run ruff check .` must stay clean
- `run.bat` runs from source; `build.bat` builds `dist\Manager-ist.exe` and `dist\Manager-ist.zip` and self-tests both

## Rules
1. Keep it small and readable: plain functions, few classes, no future-phase code, no empty modules, no dead code.
2. For a WORKSPACE, SQLite is the source of truth and opening one never creates or replaces a database. For a BOARD
   (planned, stage 1.2 and later) the CSV change files on the share are the source of truth; SQLite there is only a
   rebuildable local cache and a durable local outbox, and the program never modifies or deletes a change file.
3. Remembered workspace paths are inert strings: never stat/open/scan them at startup. Slow filesystem work (opening
   linked folders, validating a chosen path, Excel file I/O) runs in a worker thread that never touches Qt objects or
   the sqlite connection.
4. No internet, telemetry, auto-update or AI, and no sockets of our own. The corporate file server is reached only
   through ordinary Windows file calls (SMB is done by Windows). Only PySide6-Essentials, openpyxl, defusedxml at runtime.
5. All user-visible text is Hebrew; paths/ids are shown LTR via `widgets.ltr()`. No demo data in real workspaces
   (fictional data only in the explicitly named demo workspace made by `tools/make_demo_workspace.py`).
6. Never claim something was tested when it was not (Windows 10 on a clean machine is untested until someone does it).
7. Qt pitfalls are listed in `docs/DESIGN.md` section 7 - read them before touching the UI.
8. Python 3.12, ruff line length 110, type hints, `encoding=` on every text open, parameterised SQL only.
9. Commit at verified checkpoints, with the trailer `Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>`.
10. Hardware target (the owner, 2026-12-12, replaces "8-16 GB" in PHASE1_SPEC section 3): new PCs AND old ones (an Intel
    i3 10-12 years old), at least 4 GB of RAM, Windows 10 version 1809 or newer / Windows 11, 64-bit. So: no work for a
    page nobody sees, heavy modules imported on first use, nothing slow on the GUI thread, a start-up that stays short.
    Only a CPU cap that EMULATES a slow processor was used (a real old PC was never available): never write "tested
    on an old PC".
11. Version 1.0.0 goes through a corporate firewall and antivirus: keep the one exe small, with no packer, and with no
    network-capable or process-spawning code inside it (`packaging/build_check.py` fails the build if one comes back).
12. The owner's import gate rejected 1.1.0 and 1.1.1 (2026-12-14; 1.0.0 passed). Never tune the program or the build against
    detection engines or that gate: no packers, obfuscation, string tricks, spoofed file data, no hunting for what a scanner
    flags in order to hide it. IT's approval of the hash, and IT's report of the rejection, are the route (`docs/NOTE_FOR_IT.md`).
    A change that makes a feature's real footprint smaller is fine when it stands on its own merits and is described openly there.
