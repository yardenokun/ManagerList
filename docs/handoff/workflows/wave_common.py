# Generates the wave-2 workflow script (JS) from Python data so quoting is never an issue.
import json
import sys
from pathlib import Path

COMMON = """You are working in the ResearchManager repository at C:\\Users\\yarde\\OneDrive\\Desktop\\TheTaskManager (Windows; the Bash tool is Git Bash, use POSIX syntax).
FIRST read docs/PHASE2_CONTRACT.md and CLAUDE.md completely, then the spec sections named in your brief from docs/MASTER_PROMPT.md, then the SQL of researchmanager/database/migrations/m0002_work.py and m0003_workflow.py, and researchmanager/core/store.py, constants.py, errors.py, i18n/__init__.py.
Wave 1 and the schema hardening are finished and committed: these Qt-free services exist and are tested - READ their module docstrings and public functions before using them, never re-implement them: researchmanager/core/{people,classification,worktypes,workflow_defs,workflow_defs_model,workflow_defs_diff,workflow_defs_validate,workflow_io,progress,deadlines}.py (helpers in tests/helpers_*.py). Shared UI building blocks exist in researchmanager/ui/widgets/: entity_table.py (Column, EntityTable, EntityView, build_menu/popup_menu), forms.py (FormDialog), pickers.py (NullableDateEdit, ChoiceCombo), page_scaffold.py (PageScaffold, master_detail), search_box.py, empty_state.py, swatches.py (ColorSwatchPicker, IconPicker), flow_model.py (FlowGraph/FlowNode/FlowEdge), flowchart.py (FlowchartView: set_graph, select_node, zoom_*, fit_to_window, export_png, describe, signals node_clicked/selection_changed/zoom_changed) with flowchart_layout.py, tables.py (select_row). Read their docstrings and tests/test_ui_widgets.py and USE them; extend only inside your own files.
SCHEMA FOUNDATION (hardened, read PROJECT_SPECIFICATION.md section 6b and the headers of m0002/m0003 before writing SQL): every id is positive and frozen (UPDATE of an id is refused); timestamps are exactly 'YYYY-MM-DDTHH:MM:SSZ' or 'YYYY-MM-DDTHH:MM:SS.ffffffZ' (use the store helpers, never hand-format); machine keys (stage_key, field key, choice key) use the strict alphabets; names/labels/bodies must be non-blank after Unicode-whitespace trim; JSON columns that must be objects are checked; history and comment rows require an existing entity; a task/project with history cannot be hard-deleted (archive instead; has_history); task/project.work_type_id is ON DELETE RESTRICT; published/retired workflow version children are immutable; an instance changes version only with a matching LATEST workflow_migration row; every app connection runs with recursive_triggers=ON and foreign_keys=ON. OPEN ENGINE DECISION: step_template.weight may be any positive finite float but step.weight is bounded to (0, 1e15) - when the runtime instantiates a stage's templates into steps it must scale the stage's template weights (they are relative) into range, or refuse with a ValidationError; test it with a 1e100 weight. Database errors from these guards are mapped to ValidationError codes by the services; do not let a raw sqlite3.IntegrityError escape a service function.
Run Python/pytest/ruff only through uv, with: export UV_SYSTEM_CERTS=1 PYTHONUTF8=1 (example: uv run pytest tests/test_x.py -q -p no:cacheprovider). Use a shell timeout on every pytest call (example: timeout 280 uv run pytest ...) - a test that opens a REAL modal dialog hangs forever: tests must script dialogs by monkeypatching researchmanager.ui.dialogs.confirm/info/warn/choose/show_error (see tests/test_flows.py and tests/test_ui_widgets.py), and FormDialog.reject on a dirty form asks for confirmation, so patch dialogs.confirm in every test that closes a form.
Other agents are working in the same working tree at the same time on DIFFERENT files. Edit ONLY the files your brief lists (plus new files with your own prefix). Never run git. Never edit migrations, conftest.py, he.py, store.py, main_window.py, screens.py, the shared widgets listed above, or another task's files. If something you need is missing or wrong in a shared file, work around it inside your own files and REPORT it in openConcerns; do not edit shared files. Do not run the whole test suite (other agents are mid-work); run your own test files plus tests/test_i18n_catalog.py tests/test_static_bans.py and, for UI work, tests/test_ui_l10n.py (it walks every registered screen).
Quality bar: this is a real product, not a demo. No placeholder behavior, no invented data, no TODO stubs. Every refusal path and boundary is tested. All user-facing text is Hebrew via the catalog (your PART module(s) named in the brief; register nothing in he.py, the modules are already merged there); no English in messages, no string literals in Qt text setters (everything through t()). Keep functions small and documented. Latin letters only from the allowlist in tests/test_i18n_catalog.py.
Your final answer must be the structured result requested (files, public API with signatures, decisions, concerns, tests run)."""

UI_COMMON = """UI RULES (this task is user interface work):
Read the UI conventions in docs/PHASE2_CONTRACT.md section 5 and the pitfalls in CLAUDE.md (RTL, StartLabel/LtrLabel/LtrLineEdit, ltr(), select_row, fmt_date, no QFileDialog outside ui/dialogs.py). Follow the visual language of ui/launcher.py, ui/pages/overview.py and ui/theme.py (objectName styles heading/subheading/muted/primary/danger/error/card). The app is Hebrew-only RTL: primary content and the sidebar are on the RIGHT, labels right-aligned, tables have headers at the right.
You MUST look at your work: render each screen with the real theme (write a throwaway script, e.g. under tests/artifacts/<yourprefix>/, that creates the QApplication via researchmanager.ui.app.configure_application + theme.apply_theme and saves widget.grab().save('x.png') at 1100x700 and at the 960x600 page minimum), then open the PNG with the Read tool and fix every visual defect: overlapping or clipped text, wrong alignment, unreadable contrast, cramped spacing, controls that look disabled when they are not, English/Latin leftovers, unaligned columns, tiny hit targets (keep controls >= 28px high). Do this for the main states (empty, filled, selection, error message, read-only). Mention in your report what you saw and fixed.
Register EVERY new QWidget subclass in your tests/screens_<area>.py file (factories build the widget with realistic Hebrew data via tests/screen_env.py open_session) or put text-less building blocks into EXEMPT; tests/test_ui_l10n.py then checks Hebrew-only text, RTL direction and clipping at 1366x768/1920x1080 for you. Dialogs are registered too (factory returns the dialog instance).
Behavior tests use pytest-qt (qtbot) with the real controller/session fixtures from tests/conftest.py (controller, session, ro_session, make_workspace): drive widgets like a user (fill line edits, click buttons, select rows, trigger context-menu actions) and assert on the database through the services. Cover: happy path, validation errors shown inline, duplicate names, read-only session (controls disabled, services refuse), archive/restore with confirmations, keyboard (Enter/Esc/Delete where natural), selection preserved after refresh, search with niqqud/final letters.
Pages have the constructor (controller, session, parent=None) and must refresh themselves after every mutation; they must not hold stale ids; they must never block on a modal dialog in tests (patch ui.dialogs)."""

DEFECT_FOCUS_SERVICE = [
    "Correctness against the spec and the brief: re-read the spec section(s), list every requirement missed or misread, then attack boundaries, invalid input, ordering, idempotence, Hebrew/niqqud/final-letter text, archived references, and the exact numbers/dates semantics. Write adversarial tests.",
    "Integrity and safety: atomicity (force a failure midway in every compound operation and prove no partial state and no stray audit rows), read-only sessions (every mutating function must refuse and write nothing, byte-for-byte), audit trail completeness (every mutation has exactly one meaningful audit row with old/new values), DB-level bypasses (illegal SQL against the same tables), foreign-key and trigger interaction, cache columns vs recomputation, performance sanity with 2000 rows (no N+1 loops on list functions).",
]
DEFECT_FOCUS_UI = [
    "Behavior and robustness: drive the screen like a hostile, hurried user with scripted input (rapid double clicks, Enter/Esc, stale selection after another window changed data, deleting the selected row, very long Hebrew names, names with RTL/LTR marks, empty states, 500 rows), read-only sessions, errors from services shown inline, no modal dialog left unpatched, no exception leaking from a slot. Write adversarial pytest-qt tests; also make sure the tests themselves cannot hang.",
    "Visual, Hebrew and accessibility audit: render every screen/state (light AND dark theme, 100%/125%/150% scale via QT_SCALE_FACTOR in a subprocess like tests/test_ui_dpi.py does, sizes 960x600 page minimum and 1920x1080), LOOK at the PNGs with the Read tool, and report concrete defects: clipping, overlaps, RTL mistakes (text or icons on the wrong side, mirrored arrows, LTR islands that need ltr()), Latin text, poor contrast, colour-only meaning, missing accessible names/tooltips, tab order (Tab key walks the controls in a sensible RTL order), focus rings, tiny targets, truncated labels without tooltip. Fix nothing yourself; write failing tests where a defect is testable (uicheck helpers) and describe the visual ones precisely.",
]


REVIEW_PREAMBLE = """ROLE: independent skeptic reviewer of work done by another engineer. Do NOT trust their report; read the code and the spec yourself. You may NOT modify the implementation files or their tests; you write NEW adversarial test files only, named tests/test_{id}_adversarial_{lens}.py (use the lens number in the name). Report only REAL defects, each backed by a failing adversarial test you wrote (give its node id) unless it is a pure spec gap or a visual defect you describe precisely. Verify that every failing test you wrote is itself correct (a wrong test is not a defect); passing adversarial tests are kept. Use shell timeouts on pytest."""

SCRIPT_TAIL = r"""
const IMPL_SCHEMA = {
  type: 'object',
  properties: {
    filesCreated: { type: 'array', items: { type: 'string' } },
    publicApi: { type: 'array', items: { type: 'string' }, description: 'signature + one-line meaning for every public function/class other tasks will call' },
    decisions: { type: 'array', items: { type: 'string' } },
    openConcerns: { type: 'array', items: { type: 'string' } },
    testsRun: { type: 'string', description: 'exact pytest/ruff commands run and their pass counts' },
  },
  required: ['filesCreated', 'publicApi', 'decisions', 'openConcerns', 'testsRun'],
}
const REVIEW_SCHEMA = {
  type: 'object',
  properties: {
    defects: {
      type: 'array',
      items: {
        type: 'object',
        properties: {
          severity: { type: 'string', enum: ['blocker', 'major', 'minor'] },
          where: { type: 'string' },
          description: { type: 'string' },
          failingTest: { type: 'string', description: 'adversarial test node id that fails because of this defect (empty if none could be written)' },
        },
        required: ['severity', 'where', 'description', 'failingTest'],
      },
    },
    adversarialTestFile: { type: 'string' },
    specGaps: { type: 'array', items: { type: 'string' }, description: 'requirements from the spec section that are not implemented or not tested' },
    verdict: { type: 'string' },
  },
  required: ['defects', 'adversarialTestFile', 'specGaps', 'verdict'],
}
const FIX_SCHEMA = {
  type: 'object',
  properties: {
    fixed: { type: 'array', items: { type: 'string' } },
    remaining: { type: 'array', items: { type: 'string' } },
    testsRun: { type: 'string' },
  },
  required: ['fixed', 'remaining', 'testsRun'],
}

const state = {}
phase('Implement')
const results = await pipeline(
  TASKS,
  (t) => agent(
    [COMMON, t.ui ? UI_COMMON : '', (typeof RESUME === 'string' ? RESUME : ''), '', 'TASK: ' + t.title, 'Files you own: ' + t.files, '', t.brief].join('\n'),
    { label: 'impl:' + t.id, phase: 'Implement', schema: IMPL_SCHEMA },
  ).then((r) => { state[t.id] = { impl: r }; return r }),
  async (impl, t) => {
    if (!impl) return null
    const focuses = t.ui ? FOCUS_UI : FOCUS_SERVICE
    const reviews = await parallel(focuses.map((focus, i) => () => agent(
      [
        COMMON, t.ui ? UI_COMMON : '', '',
        REVIEW_PREAMBLE.replace('{id}', t.id).replace('{lens}', String(i + 1)),
        'Task under review: ' + t.title,
        'Files they own: ' + t.files,
        'Their report: ' + JSON.stringify(impl),
        '',
        'The original brief they were given (the spec of this task):',
        t.brief,
        '',
        'YOUR LENS (' + (i + 1) + ' of ' + focuses.length + '): ' + focus,
      ].join('\n'),
      { label: 'review' + (i + 1) + ':' + t.id, phase: 'Review', schema: REVIEW_SCHEMA },
    )))
    state[t.id].reviews = reviews
    return reviews.filter(Boolean)
  },
  (reviews, t) => {
    if (!reviews) return null
    const real = reviews.flatMap((r) => (r.defects || []).filter((d) => d.severity !== 'minor' || d.failingTest))
    const gaps = reviews.flatMap((r) => r.specGaps || [])
    if (!real.length && !gaps.length) return { skipped: true }
    return agent(
      [
        COMMON, t.ui ? UI_COMMON : '', '',
        'ROLE: original implementer. Independent reviewers found problems. Fix the implementation (your files only; you may edit the adversarial test files only if a test is provably wrong - say so and prove it).',
        'Task: ' + t.title, 'Files you own: ' + t.files,
        'Reviewer defects: ' + JSON.stringify(real),
        'Reviewer spec gaps: ' + JSON.stringify(gaps),
        'Make every adversarial test pass, implement every spec gap that is real (say why for each one you reject), keep all earlier tests green, ruff clean on your files, re-render and re-read screenshots for every visual defect. Report what you fixed and anything you disagree with (with proof).',
      ].join('\n'),
      { label: 'fix:' + t.id, phase: 'Fix', schema: FIX_SCHEMA },
    ).then((r) => { state[t.id].fix = r; return r })
  },
)
log('wave 2 finished: ' + results.filter(Boolean).length + '/' + TASKS.length + ' task chains completed')
return { state }
"""

