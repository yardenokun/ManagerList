# Handoff — break point, 2026-12-10 12:30 (local)

Read this first when resuming ("continue with phase 1"). The product rules are in `CLAUDE.md`, the user's
requirements in `docs/PHASE1_SPEC.md` (verbatim, they win), the module contract in `docs/DESIGN.md`.

## The situation in five lines
- The user ordered a **clean restart**; the first implementation is archived (git tag `legacy-v1`, reference copy in
  `C:\Users\yarde\OneDrive\Desktop\TheTaskManager_legacy_v1`). No user data existed (no workspaces, no app settings).
- Only **Phase 1** is to be built. When it is finished: present functionality, screenshots, the EXE location and
  status, test results, remaining issues - then **STOP and wait** for the user's explicit approval. The user repeated
  this: do not start anything after Phase 1 until told.
- Two agent waves were running when the user left; both were **stopped** (nothing is running now). Their work is on
  disk and committed in the WIP snapshot commit that follows this file. The snapshot is **not verified green**.
- At the snapshot: `uv run ruff check .` clean; `tests/test_logic.py test_db.py test_repo.py test_workspace.py` all
  pass. The UI/Excel tests and the adversarial test files were **not run as a whole**.
- Dev box is Windows 11 Home. A clean Windows 10 test is impossible here: keep it "untested" in every document.

## User requirements added during the session (do not lose)
- The app icon is the supplied engineer figure: `researchmanager/resources/app.ico` (all sizes 16-256) built from
  `packaging/app_icon_source.png`; used as window icon (`ui/app.py`), EXE icon (spec) and the sidebar logo
  (`ui/main_window.py`). **TODO: also show it on the launcher screen.** (16/24 px sizes are hard to read; offer the user
  a head-and-clipboard crop for small sizes, do not do it unasked.)
- **Every window and dialog has minimize / maximize / close buttons and is freely resizable** (DESIGN.md section 7):
  set the flags on every `QDialog` (a plain QDialog has no min/max buttons), no fixed sizes, content scales from
  1100x680 to maximized 1920x1080, main window opens maximized. Add a test that walks all windows/dialogs.
- Single `ResearchManager.exe` (one file) is preferred; onedir only with the user's approval (measure the one-file
  start-up time; if it is bad, propose onedir to the user).
- Use several agents to speed things up (the user said so); a usage limit (5 h window) killed an earlier run once.

## What exists (about 8,100 lines of code + tests)
`logic.py` (mine, finished, tested) | `db.py repo.py workspace.py` + `tools/make_demo_workspace.py` (backend agent) |
`ui/app.py widgets.py context.py launcher.py` + `main.py` (shell) | `ui/filters.py task_table.py` (toolkit) |
`ui/donut.py dashboard.py` | `ui/tasks_page.py task_dialog.py` | `ui/settings_page.py settings_lists.py` |
`excel.py ui/excel_ui.py` | `ui/main_window.py` (mine, **written but never run**: needs all pages + excel_ui) |
`packaging/ResearchManager.spec build_check.py version_info.txt`, `build.bat`, `run.bat` (mine, **never run**).
`researchmanager/selftest.py` does **not exist yet** (see below).

## Agent status at the stop
Waves are described by `docs/handoff/gen_p1.py` (`python gen_p1.py wave1|wave2 out.js [resume]`; it writes whatever
output path you give; the briefs are inside it). Journals of finished agents (their reports with APIs, decisions and
concerns): `C:\Users\yarde\.claude\projects\c--Users-yarde-OneDrive-Desktop-TheTaskManager\26414a82-adeb-4ae1-8685-002fce7d52c2\subagents\workflows\wf_3de80f6c-b65` (wave 1) and `...\wf_3b0f49e6-dd7` (wave 2) - `journal.jsonl`, one `result` line per finished agent.

| Task | impl | review 1 | review 2 | fix |
|---|---|---|---|---|
| backend (db, repo, workspace, demo tool) | done | done | done | **stopped mid-way** |
| shell (app, widgets, context, launcher, main.py) | done | done | **stopped** | not started |
| toolkit (filters, task table) | done | done | done | **stopped mid-way** |
| dashboard (donut, dashboard page) | done | **stopped** | done | not started |
| settings (settings page + lists) | done | **stopped** | **stopped** | not started |
| tasks (tasks page, task dialog) | **stopped** (tests being fixed) | - | - | - |
| excel (excel.py, excel_ui.py) | **stopped** | - | - | - |

Reviewer-written adversarial tests already in the tree: `tests/test_backend_adversarial_{1,2}.py`,
`tests/ui/test_{toolkit,shell,dashboard,settings}_adversarial_*.py`. A failing one is an unresolved defect.

## How to continue
1. `git status`, `export UV_SYSTEM_CERTS=1 PYTHONUTF8=1`, `uv run ruff check .`, then the whole suite in the background
   with a shell timeout: `timeout 1500 uv run pytest -q -p no:cacheprovider -x` (drop `-x` to see everything).
   Never run two suites at once. Tests that open a real modal dialog hang: they must patch `widgets.say/ask/...`.
2. Finish the stopped agents **in continue mode** (it audits, runs all adversarial tests, fixes, finishes):
   `python docs/handoff/gen_p1.py wave1 w1b.js resume` and `... wave2 w2b.js resume`, then `Workflow({scriptPath})`.
   Both waves can run together. Each chain repeats review + fix, which is fine. If usage runs out, rerun the same call.
3. **Integration pass (mine, after the waves):**
   - full suite green, ruff clean; run `main.py` from source (`run.bat`) with a demo workspace
     (`uv run python tools/make_demo_workspace.py <folder>`) and click through every page;
   - first real run of `ui/main_window.py` (check the names it imports exist: `excel_ui.import_tasks_dialog`,
     `import_project_dialog`, `save_import_template_dialog`, `export_tasks_dialog(ctx,parent,filtered=)`,
     `refresh_workbook_dialog`, `DashboardPage.open_tasks_requested`) and `main.py` wiring (launcher
     `workspace_opened` -> MainWindow, `workspace_closed` -> launcher again);
   - `researchmanager/selftest.py`: `run(out_path) -> int` headless smoke test used by the EXE: real QApplication,
     temp workspace, add lookups/tasks through the repo, build `MainWindow` and grab it (proves Qt plugins + SVG icons
     in the frozen exe), refresh the workbook and re-import it into a second workspace, backup, assert
     `PySide6.QtNetwork` not imported; write OK/FAIL lines; hook it into `main.py --self-test --self-test-out`;
   - window buttons/resizing rule (above), launcher logo, main window maximized;
   - small repo/UI gaps noted by agents (read their `openConcerns` in the journals): last active `done`/`not_started`
     status cannot be archived (repo rule + settings UI), archived rows greyed in `TaskTable`;
   - prune unused icons in `resources/icons` (the audit expects >= the ones used), keep `packaging/licenses`.
4. `build.bat` (tests, PyInstaller one-file, `packaging/build_check.py` audit via `build/bundle_manifest.txt`, EXE
   `--self-test`). Run the EXE by hand on this Windows 11 box, record start-up time. Win10: **untested**.
5. Screenshots of every page and dialog at 1366x768 and 1920x1080 into `docs/screenshots/` (use the demo workspace and
   `widget.grab()`); look at them yourself and fix defects. Then README (concise), known limitations, actual test
   results (`IMPLEMENTATION_STATUS`-style section in README), commit, and present to the user. **Then stop.**

## Decisions already taken (documented, reversible)
- Summary cards: "בתהליך" = kinds in_progress+waiting+blocked; "באיחור"/"קרוב" are deadline states of OPEN tasks and
  overlap with status counts; completion rate = done / (total - cancelled). Filters by month/year/range use the
  **current due date**; tasks without one never match a date filter. Person grouping/filter = the primary responsible
  only (no double counting). Urgent list = open tasks sorted by the user's ordered criteria, ties by task number.
- Workspace = folder: `workspace.db` (authoritative), `workspace.json` (view prefs + workbook sync state),
  `ResearchManager.xlsx` (explicit refresh; never overwritten silently), `backups/` (newest 10). Settings that change
  calculations live in the DB. No demo data in real workspaces; the demo tool is dev-only.
- Network/OneDrive workspace paths: warn + confirm (default cancel), never silently proceed. Recents are inert strings.
- Import never updates existing tasks; duplicates default to "skip"; unknown status/priority = invalid row.

## Open questions for the user (ask at the end, do not decide silently)
One-file vs folder if start-up is slow; small-size icon crop; native-speaker review of the Hebrew wording (agents wrote
it); whether the demo workspace tool should become a visible launcher option.
