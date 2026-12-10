# Handoff — break point in Phase 2 (written 2026-12-10 ~10:45 local)

Read this first when resuming. It records exactly where the Phase 2 build stopped and how to continue.
Product rules live in `CLAUDE.md`, the spec in `docs/MASTER_PROMPT.md`, the Phase 2 contract in
`docs/PHASE2_CONTRACT.md`, decisions in `PROJECT_SPECIFICATION.md` (sections 6a and 6b).

## Git state
- Last **verified** commit: `b3d6483` "CP2-wip: Phase 2 services, shared widgets, flowchart, hardened schema".
  At that commit the full suite (without `tests/test_ui_dpi.py`) exited 0 and `ruff check .` was clean.
- The commit made right after this file is a **WIP snapshot, not verified green**: Wave 2 agents were still
  editing files when it was taken. Never describe it as a checkpoint. The next verified checkpoint replaces it.

## What exists
- Done and committed in `b3d6483`: Qt-free services (progress, deadlines, people, classification, worktypes,
  workflow definitions + IO), shared UI widgets (entity table, forms, pickers, page scaffold, swatches, flow
  model), the QPainter flowchart widget, and the hardened schema (m0002/m0003, `migrations/sqlparts.py`).
- Five tests are **strict xfail** on purpose (documented limits; see `tests/test_schema_hardening_attack_a.py`
  and `tests/test_schema_hardening_limits.py`). Do not "fix" them silently.
- In the working tree, from Wave 2 (not yet verified together):
  - Services: `core/projects.py`, `tasks.py`, `steps.py`, `work_common.py`, `work_progress.py`, `seed.py`,
    `seed_data.py`, `resources/templates/`, `core/workflow*.py` (runtime, migration, preview, events, read/write).
  - UI: `ui/pages/people.py`, `ui/pages/classification.py`, `ui/widgets/classification_*.py`,
    `ui/widgets/metadata_form.py`, `fields_table.py`, `ui/editors/*` (person, worktype, field, stage, transition,
    gate, publish dialogs and the workflow designer).
  - Many new tests plus reviewer-written `tests/test_*_adversarial_*.py` files.

## Wave 2 workflow at the break (run `wf_3f249ce4-d8c`, script `wave2c_resume.js`)
Launched in "resume" mode because the first attempt (`wf_00dc918d-76f`) died on the API usage limit with all 7
implementers cut off. Per task the chain is: implement -> two skeptical reviewers write adversarial tests -> fix.

| Task | Implement | Review 1 | Review 2 | Fix |
|---|---|---|---|---|
| seed | done | done | done | done |
| runtime (workflow engine) | done | done | done | done |
| work_core (projects/tasks/steps) | done | done | done | **running** |
| ui_people | done | done | done | **running** |
| ui_classification | done | done | done | **running** |
| ui_worktypes (type/field editors, metadata form) | done | done | done | **running** |
| ui_designer (workflow designer, dialogs) | **running** | - | - | - |

Per-agent return values (APIs, decisions, concerns) are in
`C:\Users\yarde\.claude\projects\c--Users-yarde-OneDrive-Desktop-TheTaskManager\26414a82-adeb-4ae1-8685-002fce7d52c2\subagents\workflows\wf_3f249ce4-d8c\journal.jsonl`
(one `result` line per finished agent). Read it before re-doing anything.

## How to continue
1. `git status --short`, then `export UV_SYSTEM_CERTS=1 PYTHONUTF8=1`; `uv run ruff check .`.
2. If the workflow is still alive in the session, wait for its completion notification. Otherwise check
   which agents finished (journal above) and finish the rest **in continue mode**:
   `python docs/handoff/workflows/gen_wave2.py <task ids> out.js resume` (edit the hard-coded output path at the
   bottom of the generator) then `Workflow({scriptPath})`. For a task whose implementer finished but whose fixer
   did not, a single "make every failing adversarial test of task X pass without weakening it" agent is enough.
   `ui_designer` needs implement + review + fix if it did not finish.
3. Full suite in the background with a shell timeout (about 50 minutes):
   `timeout 2700 uv run pytest tests -q -p no:cacheprovider --deselect tests/test_ui_dpi.py -rfE`.
   Every failure must be fixed or explained. Then `uv run ruff check .`, then commit as a verified checkpoint
   with the trailer `Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>`.
4. **Wave 3** (not launched): `docs/handoff/workflows/wave3.js` (regenerate with `gen_wave3.py all wave3.js`
   after changing `wave_common.py`). Six UI tasks that depend on the Wave 2 services: history view + person
   workload, workflow panel + transition/start/migration dialogs, new-item dialog, work types page, projects
   page, tasks page.
5. **Integration (Wave 5 / CP2):**
   - The GUI-only test: build a brand-new work type with fields and stages ONLY through the GUI (pytest-qt) and
     use it for a task and a subproject.
   - Multi-lens adversarial review of the whole phase; run `tests/test_ui_dpi.py` (renders every screen at
     100/125/150 % and dark mode) and look at the screenshots.
   - `build.bat` (tests, PyInstaller, bundle audit, EXE `--self-test`).
   - Update `IMPLEMENTATION_STATUS.md`, `README.md`, `CHANGELOG.md`, `CLAUDE.md` (still describe Phase 1).
   - Commit CP2. Then Phase 3 (storage roots, resources, folder templates, journaled file operations) and
     Phase 4 (filters, dashboard, QPainter charts, pivots, Excel, demo workspace, docs, SBOM) -> CP3, CP4 = MVP.

## Things to remember
- **Usage limit:** a 5-hour limit was hit once. Seven concurrent heavy agents burn it fast; if a run dies,
  `resumeFromRunId` replays finished agents from cache (same session only), unfinished ones need the
  continue-mode prompt (`resume` argument of `gen_wave2.py`).
- **Open engine decision (given to the runtime task):** `step_template.weight` is any positive finite float but
  `step.weight` is bounded to (0, 1e15); instantiation must scale the stage's template weights or refuse.
  Verify the runtime tests cover a 1e100 weight.
- **Open product questions, not yet put to the user:** the exact definition of "delayed"; whether skipped
  required stages count in stage progress; `equal_subprojects` weighting semantics.
- **Pending evidence (must stay "pending" in `IMPLEMENTATION_STATUS.md`):** clean Windows 10 VM, real network
  drives, real Office; native-speaker review of all Hebrew wording written by agents.
- Tests that open a real modal dialog hang forever: patch `researchmanager.ui.dialogs.*`, and always use a shell
  `timeout`. Never run two full suites at once (they share temp dirs and Qt).
- Workflow script generators in `docs/handoff/workflows/` write to a hard-coded scratchpad path; change it.
  `ruff` skips `docs/handoff`.
