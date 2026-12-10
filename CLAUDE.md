# מנהל-יסט (ResearchManager) — working conventions

Small, local, offline, **Hebrew-only RTL** Windows desktop app for GENERAL task and project management (not only research),
PySide6 + SQLite, shipped as one `ResearchManager.exe`. Its name for users is **מנהל-יסט** (`researchmanager.APP_NAME`).
This is a **clean restart**: the first implementation is archived (git tag `legacy-v1`, reference copy in
`..\TheTaskManager_legacy_v1`). Requirements: `docs/PHASE1_SPEC.md` (the user's words win). Design/contract:
`docs/DESIGN.md`. **Implement Phase 1 only; stop and wait for the user's approval before anything else.**

## Commands (always through uv)
- `set UV_SYSTEM_CERTS=1` (pip/uv TLS fails on this machine without it) and `set PYTHONUTF8=1`
- `uv run pytest -q` (offscreen Qt; use a shell `timeout`) / `uv run ruff check .` must stay clean
- `run.bat` runs from source; `build.bat` builds `dist\ResearchManager.exe` and self-tests it

## Rules
1. Keep it small and readable: plain functions, few classes, no future-phase code, no empty modules, no dead code.
2. SQLite is the source of truth; opening a workspace never creates or replaces a database.
3. Remembered workspace paths are inert strings: never stat/open/scan them at startup. Slow filesystem work (opening
   linked folders, validating a chosen path, Excel file I/O) runs in a worker thread that never touches Qt objects or
   the sqlite connection.
4. No network, telemetry, auto-update, AI. Only PySide6-Essentials, openpyxl, defusedxml at runtime.
5. All user-visible text is Hebrew; paths/ids are shown LTR via `widgets.ltr()`. No demo data in real workspaces
   (fictional data only in the explicitly named demo workspace made by `tools/make_demo_workspace.py`).
6. Never claim something was tested when it was not (Windows 10 on a clean machine is untested until someone does it).
7. Qt pitfalls are listed in `docs/DESIGN.md` section 7 - read them before touching the UI.
8. Python 3.12, ruff line length 110, type hints, `encoding=` on every text open, parameterised SQL only.
9. Commit at verified checkpoints, with the trailer `Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>`.
