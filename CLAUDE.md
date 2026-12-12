# מנהל-יסט (Manager-ist) — working conventions

Small, local-first, LAN-only (no internet), **Hebrew-only RTL** Windows desktop app for GENERAL task and project management
(not only research), PySide6 + SQLite, shipped as one `Manager-ist.exe`. Its name for users is **מנהל-יסט**
(`manager_ist.APP_NAME`). This is a **clean restart**: the first implementation is archived (git tag `legacy-v1`, reference
copy in `..\TheTaskManager_legacy_v1`). Requirements: `docs/PHASE1_SPEC.md` (the user's words win). Design/contract:
`docs/DESIGN.md`. **Phase 1 is closed. The next phase (shared team board, import, templates, Word documents) is
`docs/PHASE2_PLAN.md`, from the owner's requirements in `docs/PHASE2_SPEC.md`: implement ONE STAGE AT A TIME and stop
and wait for the user's approval after each stage. Approved so far: stage 1.0 (the shared-folder probe) only; in addition,
on 2026-12-12 the owner asked directly for the creation of project and step folders with explanation files and ready formats
(a part of stage 2.3: no checklist, per-type templates or alternative destinations) and for an Excel task-list template,
which are built; the shared board and the Word documents (stage 3.1) are not started.**

## Commands (always through uv)
- `set UV_SYSTEM_CERTS=1` (pip/uv TLS fails on this machine without it) and `set PYTHONUTF8=1`
- `uv run pytest -q` (offscreen Qt; use a shell `timeout`) / `uv run ruff check .` must stay clean
- `run.bat` runs from source; `build.bat` builds `dist\Manager-ist.exe` and self-tests it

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
