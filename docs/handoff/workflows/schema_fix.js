export const meta = {
  name: 'phase2-schema-hardening',
  description: 'Fix the 25 schema/foundation defects found by the schema adversarial suite (m0002/m0003, workspace migration+seed atomicity, backup naming, store.check_date), then verify with two independent attackers',
  phases: [
    { title: 'Fix', detail: 'foundation owner edits migrations in place' },
    { title: 'Verify', detail: 'two independent attackers re-attack the hardened schema' },
    { title: 'Repair', detail: 'fix anything the attackers prove' },
  ],
}

const COMMON = [
  'You are working in the ResearchManager repository at C:\\Users\\yarde\\OneDrive\\Desktop\\TheTaskManager (Windows; the Bash tool is Git Bash, use POSIX syntax).',
  'FIRST read docs/PHASE2_CONTRACT.md and CLAUDE.md completely, then docs/MASTER_PROMPT.md sections 6-11, 16 and 27, then researchmanager/database/migrations/m0001_core.py, m0002_work.py, m0003_workflow.py, database/connection.py, database/migrate.py, core/workspace.py, services/backup.py, core/store.py, core/constants.py.',
  'Run Python/pytest/ruff only through uv, with: export UV_SYSTEM_CERTS=1 PYTHONUTF8=1 (example: timeout 280 uv run pytest tests/test_schema_work.py -q -p no:cacheprovider). Always use a shell timeout on pytest; a test that opens a real modal dialog hangs forever.',
  'Never run git. The migrations are UNRELEASED, so they are edited IN PLACE (no new migration modules); keep constants.py and the schema fingerprint logic consistent. Only the flowchart agent is active elsewhere (files ui/widgets/flowchart*.py, tests/test_ui_flowchart*.py, tests/screens_flowchart.py); do not touch those. You may run the whole suite except tests/test_ui_dpi.py (timeout 900 uv run pytest tests -q -p no:cacheprovider --deselect tests/test_ui_dpi.py - never stop at the first failure, read all failures).',
  'Quality bar: real product. Every fix is proven by a test. Keep the DB the owner of invariants but never make legal operations fail: the wave-1 services (core/people, classification, worktypes, deadlines, progress, workflow_defs*, workflow_io) and their tests must stay green.',
].join('\n')

const DEFECTS = `
The schema adversarial suite (tests/test_schema_work.py, tests/test_schema_workflow.py, tests/test_schema_migration.py) contains deliberate failing tests named test_BUG_* that prove these defects. Read those tests and fix the SCHEMA/FOUNDATION (not the tests, unless a test is provably wrong - then say so with proof):
HIGH 1 INSERT OR REPLACE bypasses every DELETE-based guard (append-only audit_log/progress_history/deadline_history/gate_decision/transition_event/workflow_migration, workflow_version lifecycle lock, stage_def lock, field_definition immutability) because recursive_triggers is OFF. Fix at the root: PRAGMA recursive_triggers=ON in database/connection.py for every app connection (document it in the module docstring and test that every connection path sets it), AND where a guard should not depend on a pragma (immutability / append-only tables) ALSO add a BEFORE INSERT trigger rejecting an INSERT whose id already exists (OR REPLACE replaces by PRIMARY KEY or any UNIQUE index - think about uid UNIQUE too: a REPLACE via a conflicting uid also deletes the old row). Prove both paths.
HIGH 2 gate_def / deliverable_def / step_template can be attached to a stage of a PUBLISHED version by declaring a draft version_id (insert and update); only transition_def has a same-version trigger. Add BEFORE INSERT and BEFORE UPDATE same-version triggers (child_version_mismatch) on all three, and re-verify the complete matrix of child tables vs published/retired immutability.
MEDIUM 3 project/subject self-parent on INSERT and cycles via deferred foreign keys: cycle triggers are BEFORE UPDATE only -> add AFTER INSERT cycle triggers (and keep UPDATE) for project and subject.
MEDIUM 4 cycle guard never terminates below an existing cycle (ancestor CTE uses UNION ALL): use UNION in project_no_cycle and subject_no_cycle (and any other recursive CTE trigger).
MEDIUM 5 machine-key CHECKs misuse GLOB ('[a-z][a-z0-9_]*' = letter + one char + ANYTHING; legal one-letter key refused). Applies to field_definition.key, field_choice.key and stage_def.stage_key: CHECK (key GLOB '[a-z]*' AND key NOT GLOB '*[^a-z0-9_]*') (choice keys '[a-z0-9]*' with the same tail) - and keep the services (core/worktypes.py KEY_RE etc.) consistent (read how they validate keys; if they allow a single character keep, otherwise align and document).
MEDIUM 6 field_choice can be re-parented / re-keyed: add a field_choice_immutable BEFORE UPDATE trigger for field_id and key (and a BEFORE DELETE trigger refusing hard DELETE of a choice referenced by any *_field_choice / v_choice_id value, while still allowing the ON DELETE CASCADE path of deleting a whole field_definition only if hard-deleting a field is legal at all - check what worktypes.py does and keep its tests green).
MEDIUM 7 field_definition immutability bypassed by INSERT OR REPLACE (see HIGH 1: BEFORE INSERT trigger on existing id).
MEDIUM 8 deleting a work_type untypes historical work: task.work_type_id/project.work_type_id are ON DELETE SET NULL. Spec 10: archive referenced definitions, don't delete historical work. Use ON DELETE RESTRICT (check every other FK that must not silently untype/reclassify history and decide consistently: category/subject/priority/status_label are classification and 'rename/archive without breaking records' - decide SET NULL vs RESTRICT per spec section 8 and justify in a comment; tests must pin the decision) and make worktypes/classification services' delete paths report in_use instead of a raw IntegrityError.
MEDIUM 9 workflow_version can be INSERTed directly as published/retired: BEFORE INSERT ... WHEN NEW.status <> 'draft' -> RAISE(ABORT,'version_bad_transition').
MEDIUM 10 stage_def.version_id movable: BEFORE UPDATE OF version_id ON stage_def -> RAISE(ABORT,'stage_version_immutable').
MEDIUM 11 stage_instance.stage_key not tied to stage_def.stage_key: BEFORE INSERT/UPDATE trigger stage_key_mismatch.
MEDIUM 12 gate_decision.gate_def_id and deliverable_instance.deliverable_def_id may belong to a different stage than stage_instance_id: BEFORE INSERT (and UPDATE where updatable) triggers gate_stage_mismatch / deliverable_stage_mismatch.
MEDIUM 13 workflow_migration rows not validated against the instance: BEFORE INSERT trigger asserting from_version_id = the instance's current version_id, to_version_id <> from_version_id, both versions of the same definition, target published.
MEDIUM 14 override audit trail accepts blank actor_label or whitespace-only reason (SQLite trim() strips only U+0020): CHECK length(trim(actor_label, <all whitespace set>)) > 0 on every history table with an actor, and the same full-whitespace trim for override_reason.
MEDIUM 15 (core/workspace.py) _migrate_with_backup commits migrate() then seeds defaults in a SECOND transaction; if apply_defaults raises the file is already at the latest version and the seed is never retried. Fix: run the seed in the SAME transaction as the schema migration (or an after-hook executed inside migrate()'s transaction) so both succeed or neither does; for CREATE (fresh file) the seed already runs before the atomic rename - keep that.
LOW 16 (services/backup.py) pre-migration backup name has one-second resolution; a retry within the same second is refused with 'exists': on collision append -2/-3 (never overwrite).
LOW 17 stage_instance.instance_id updatable to an instance pinned to another version: fire the same-version trigger on UPDATE OF stage_def_id, instance_id.
LOW 18 published workflow_version uid and created_at mutable: extend the lifecycle trigger (NEW.uid IS OLD.uid AND NEW.created_at IS OLD.created_at for non-draft).
LOW 19 based_on_version_id may reference a version of another definition: BEFORE INSERT/UPDATE trigger.
LOW 20 polymorphic comment / history rows may reference non-existent entities and comments survive hard delete of their entity: BEFORE INSERT existence triggers per entity_kind (comment, progress_history, deadline_history, deadline_policy scope rows when scope_id refers to an entity) and AFTER DELETE triggers on task/project/work_type removing their comments and orphan deadline_policy rows (history tables are append-only audit: decide with the spec what happens to history of a hard-deleted entity - hard delete is only allowed for entities without history anyway - keep consistent and test).
LOW 21 whitespace-only names pass the non-blank CHECKs (13 targets in m0002, 5 in m0003): use trim(x, ' '||char(9,10,11,12,13,160,12288)) everywhere a non-blank check exists.
LOW 22 task_field_value/project_field_value accept v_text = '' although an empty value is the absence of a row: CHECK (v_text IS NULL OR length(trim(v_text, <whitespace set>)) > 0).
LOW 23 weight > 0 accepts +Infinity: CHECK (weight IS NULL OR (weight > 0 AND weight < 1e15)) for step weights and agg_weight (and any other REAL weight/percent/hours column where infinity or NaN breaks the progress engine; NaN cannot be stored in SQLite but check).
LOW 24 json_valid accepts arrays/scalars for notify_json and rules_json: CHECK (json_type(x) = 'object') where an object is required (check recurrence_json, plan_json, changes_json etc. and decide per column what shape is required).
LOW 25 append-only history accepts garbage it can never repair: CHECK (julianday(occurred_at) IS NOT NULL), non-blank actor, deadline_history old/new valid dates, progress_history percent with denominator <= 0.
Extra items from the wave-1 reviewers (foundation owner decisions): (a) core/store.py check_date uses len==10 + date.fromisoformat and Python 3.12 accepts ISO week dates like '2026-W01-1' of length 10: use a strict regex then fromisoformat; test it. (b) deadline_policy.scope_id polymorphic rows must not survive hard deletion of their task/project/work_type (see LOW 20). (c) field/choice key CHECKs (MEDIUM 5). (d) the DB CHECK on deadline_policy only enforces >= 0: also guard an upper sanity bound (the service enforces 365 days as the editable range; the DB just guards sanity) - optional, decide.
After fixing: rename each fixed test_BUG_* to test_* (they must pass), keep every other schema test passing, add the missing test for anything you changed that no BUG test covers, and make sure the migration test (v1 -> latest with backup) and tests/test_workspace_create_open.py and tests/test_backup_restore.py pass.
`

const FIX_SCHEMA = {
  type: 'object',
  properties: {
    changed: { type: 'array', items: { type: 'string' } },
    decisions: { type: 'array', items: { type: 'string' } },
    notFixed: { type: 'array', items: { type: 'string' } },
    testsRun: { type: 'string' },
  },
  required: ['changed', 'decisions', 'notFixed', 'testsRun'],
}
const VERIFY_SCHEMA = {
  type: 'object',
  properties: {
    defects: {
      type: 'array',
      items: {
        type: 'object',
        properties: {
          severity: { type: 'string', enum: ['blocker', 'major', 'minor'] },
          description: { type: 'string' },
          reproSql: { type: 'string' },
          failingTest: { type: 'string' },
        },
        required: ['severity', 'description', 'reproSql', 'failingTest'],
      },
    },
    legalOperationsBroken: { type: 'array', items: { type: 'string' } },
    verdict: { type: 'string' },
  },
  required: ['defects', 'legalOperationsBroken', 'verdict'],
}

phase('Fix')
const fix = await agent(
  [COMMON, '', 'ROLE: foundation owner. ' + DEFECTS, '', 'Report exactly what changed, the decisions you took (with reasons), anything you did NOT fix (with reasons), and the exact test commands run with pass counts (run the WHOLE suite except tests/test_ui_dpi.py at the end and report every failure, even in other areas).'].join('\n'),
  { label: 'fix:schema', phase: 'Fix', schema: FIX_SCHEMA },
)

phase('Verify')
const LENSES = [
  'LENS A - bypass hunting: assume the fixes are incomplete. Try to defeat EVERY guard with legal-looking SQL: INSERT OR REPLACE / REPLACE INTO / UPSERT (ON CONFLICT DO UPDATE), UPDATE OF column lists that dodge triggers, multi-row statements, deferred foreign keys, PRAGMA defer_foreign_keys, direct DELETE then re-INSERT, INSERT ... SELECT, trigger firing order, recursive_triggers OFF on a connection opened by a foreign tool (document what remains possible and whether the BEFORE INSERT id/uid-exists triggers still protect it), published/retired version immutability on EVERY child table and column, append-only tables, cycle guards on pre-existing cyclic data (must terminate), key CHECKs with every odd character (Hebrew, newline, NUL, uppercase, unicode lookalikes), whitespace variants (U+00A0, U+3000, tabs), weights (inf, 1e308, -0.0), json shapes. Write NEW tests in tests/test_schema_hardening_attack_a.py (failing tests = proven holes; use the name test_HOLE_*).',
  'LENS B - collateral damage: assume the fixes over-reach. Prove that every LEGAL operation the services and the spec need still works: run the full suite (without tests/test_ui_dpi.py) and read every failure; exercise realistic flows through the services (create/duplicate/archive/restore people, classification, work types with fields and choices, workflow definitions: draft, clone, edit, publish, retire, import/export; deadline policies; progress/history writes), the v1->latest migration with data, read-only open (zero writes), backup/restore/duplicate, creating a workspace with the seed, opening 3 workspaces in a row, schema fingerprint stability across two fresh databases, performance of the new triggers (insert 20000 steps/audit rows/field values; each trigger must be O(1)/indexed - use EXPLAIN QUERY PLAN on the trigger bodies and measure). Check ON DELETE RESTRICT changes do not break archive flows or the services error mapping (in_use). Write NEW tests in tests/test_schema_hardening_attack_b.py (failing tests = proven regressions; use the name test_REGRESSION_*).',
]
const verdicts = await parallel(LENSES.map((lens, i) => () => agent(
  [COMMON, '', 'ROLE: independent skeptic of the schema hardening just done by someone else. Do NOT trust their report. Their report: ' + JSON.stringify(fix), 'Read the migrations, triggers, workspace.py, backup.py, store.py changes and the previous BUG tests yourself.', 'You may NOT modify migrations or service code; only add your new test file. Every defect you report must be backed by a failing test you wrote (a wrong test is not a defect). ' + lens].join('\n'),
  { label: 'verify' + (i + 1) + ':schema', phase: 'Verify', schema: VERIFY_SCHEMA },
)))

const real = verdicts.filter(Boolean).flatMap((v) => (v.defects || []).filter((d) => d.severity !== 'minor' || d.failingTest))
const broken = verdicts.filter(Boolean).flatMap((v) => v.legalOperationsBroken || [])
if (!real.length && !broken.length) {
  log('schema hardening verified: no defects found by either attacker')
  return { fix, verdicts, repair: null }
}
phase('Repair')
const repair = await agent(
  [COMMON, '', 'ROLE: foundation owner again. Two independent attackers found problems in your schema hardening.', 'Defects: ' + JSON.stringify(real), 'Legal operations broken: ' + JSON.stringify(broken), 'Fix them in the schema/foundation (not in the attack tests unless provably wrong - prove it), rename the fixed test_HOLE_*/test_REGRESSION_* tests to test_*, then run the WHOLE suite except tests/test_ui_dpi.py and report every failure. Report what you changed and what you disagree with (with proof).'].join('\n'),
  { label: 'repair:schema', phase: 'Repair', schema: FIX_SCHEMA },
)
return { fix, verdicts, repair }
