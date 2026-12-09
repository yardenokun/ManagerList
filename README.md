# ResearchManager — מערכת ניהול מחקר ופרויקטים

A local-first, fully offline, Hebrew-only (RTL) Windows desktop application for managing research and engineering
work: workspaces, projects, tasks, people, user-defined work types and workflows. No network access, no telemetry,
no installer, and nothing to install on the target PC (no Python, no SQL Server).

**Status:** Phase 1 (launcher, workspace storage, safety, backup/restore) is implemented and verified; Phases 2–4
(work model, custom types and workflows, storage, views, dashboard, Excel) are not started. See
[IMPLEMENTATION_STATUS.md](IMPLEMENTATION_STATUS.md) for exactly what is verified and what is still pending.

## Run
End users: copy the whole `dist\ResearchManager` folder to the PC and start `ResearchManager.exe`.

Developers (one-time download of Python 3.12 and the pinned packages through [uv](https://docs.astral.sh/uv/)):

    set UV_SYSTEM_CERTS=1
    run.bat                 :: run from source
    uv run pytest -q        :: tests
    build.bat               :: tests + build + bundle audit + EXE self-test  ->  dist\ResearchManager\

`ResearchManager.exe --self-test --self-test-out report.txt` creates, opens, backs up, restores and duplicates a
throwaway workspace in a temp folder and writes a report (exit code 0 = all passed).

## What you get today
- A neutral launcher on every start. "Recent workspaces" are remembered as plain text and are **never probed**
  (a dead network share cannot hang the app).
- Create / open (read-write or read-only) / import a local copy / restore from backup / duplicate / backup.
- A workspace is one `.rmdb` file (SQLite). Opening never creates or overwrites a file; read-only means nothing is
  written at all; a second writer is offered read-only; network and OneDrive/Dropbox locations are refused for live
  databases with an explanation.
- Hebrew RTL UI, light/dark theme, bundled Noto fonts and Tabler icons (licenses in `packaging/licenses`).

## Layout
`researchmanager/` (app) · `tests/` · `packaging/` (spec, version info, bundle audit) · `docs/MASTER_PROMPT.md` (full
requirements) · `PROJECT_SPECIFICATION.md` · `IMPLEMENTATION_STATUS.md` · `CLAUDE.md` (conventions and pitfalls).
