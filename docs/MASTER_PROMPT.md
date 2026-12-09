# ResearchManager — Master implementation prompt

## 1. Assignment

Act as a senior Python/Windows desktop engineer, database architect, UI/UX designer and security engineer. Build ResearchManager as a complete, local-first research, engineering, project and task management system. Implement working code, tests and runnable releases, not merely plans or mockups. Enter information once and reuse it in tasks, projects, team views, progress, pivots, charts, calendars, schedules, follow-ups, research reviews, workflow diagrams and email packages. Support user-defined work types and lifecycle stages, not only predefined categories.

The prompt, code identifiers and developer-facing technical documentation may be English. **The entire user-facing program must be Hebrew, with native right-to-left (RTL) layout.** See mandatory localization requirements below. AI/LLMs, AI runtimes and APIs are excluded. A conventional local CLI is optional later.

## 2. Mandatory environment and deployment constraints

Target Windows 10, provisionally x64 (verify exact build and architecture); 8 GB RAM minimum, 16 GB recommended, ordinary CPU, no GPU. Deliver ResearchManager.exe with bundled interpreter, Qt, SQLite and dependencies: target PC may lack Python, pip, SQL software, Node.js and development tools. Office is installed; edition, bitness and Outlook availability are unknown. Core functionality must not depend on Office automation.

Run locally with neither internet nor internal network required. No cloud, external account/sign-in, telemetry, online license check, CDN, external API, automatic online update, unnecessary listener, network discovery or default background service. Standard Windows user operation subject to IT approval. No bypass of security controls. Internal shares are optional and explicitly authorized only; differing access rights, read-only folders, changed permissions and disconnected drives are ordinary conditions. Design for inspection, offline distribution and approved updates. Test and package from Phase 1; never claim compatibility, approval or an EXE build without evidence. Non-Windows development requires Windows build scripts and honest pending Windows validation.

## 3. Architectural direction

Readable modular monolith: PySide6 GUI, validated application/business logic, data access and filesystem/Office/reporting/notification services. Keep calculations independent of widgets; optional CLI shares operations. Prefer cohesive modules/functions over needless classes, factories, layers or microservices.

Provisional stack: Python 3.12 and Qt/PySide6 6.8 Windows compatibility baseline; embedded SQLite, SQLAlchemy/Alembic or documented equivalent; pandas/NumPy as useful; lightweight Qt charts or fully local Plotly/Matplotlib; NetworkX; openpyxl, python-docx, python-pptx, offline RTL-capable PDF generator; pywin32 for approved COM; pathlib/os/shutil; safe YAML; pytest; PyInstaller. APScheduler/psutil/Pydantic only if justified. Verify compatible versions/licenses, pin tested dependencies and add progressively. Bundle all visual assets, no external web resources.

Separate EXE, per-user preferences, workspace DB, physical project folders, exports and backups. A project is a logical entity, not a folder. Stable IDs survive renames, moves, reclassification and archive.

## 4. Workspace launcher — critical behavior

Every launch starts at a neutral workspace selector, NOT the previously used workspace. Provide Hebrew Create/Open/Recent/Import/Restore/Settings/Clear-history actions. Workspaces are independent management environments (personal work, research department, development, purchasing, laboratory, etc.). A user may close a workspace and return to the launcher.

Remember names, paths and last-opened dates in local per-Windows-user settings. Recent entries are inert strings: show "לא נבדק" and do not open, stat, resolve, enumerate, thumbnail, validate or otherwise probe remembered paths at startup. Do not scan drives or shares, initialize Outlook, open project resources or check unopened workspace deadlines. Avoid file-dialog initial directories, shell icons, auto-completion and preview behavior that implicitly touches remembered network locations. Start browsing at a known local location unless the user explicitly chooses another. Clear/remove history without contacting its targets.

Only an explicit Create/Open/Import/Restore selection authorizes the corresponding bounded access. Keep the launcher responsive if that path is unavailable. Validate existing workspace format/schema before opening; opening must never silently create a new database or replace an existing one. Offer an appropriate read-only view or clear failure when writes are not authorized. Never auto-load a workspace on restart or merely because it was last used.

## 5. Local workspace storage and preferences

One independent live SQLite DB per workspace, at an authorized local path selected by the user. Create/open/close/duplicate/archive, backup/restore, explicit import/export; workspace ID, format marker and schema version. Provide folder or DB-file selection and creation confirmation. Reject unsafe live DB storage on SMB/mapped shares or unsupported sync filesystems; never permit simultaneous direct network SQLite writes. Offer local live DB with authorized network resource links or consistent snapshot exchange. Never silently present an unsynchronized copy as shared. Guard concurrent local writers. Read-only mode never migrates, backs up, writes audit events or reminders into the DB.

Store per-Windows-user settings in %LOCALAPPDATA%/ResearchManager/ with atomic writes (safe YAML or Qt settings). Remember recent workspaces, last browse/import/export directories, window geometry, theme, column order/widths and per-user storage mappings. Per-workspace/user UI state: last project/task, expanded tree, filters, saved views, charts, calendar, template preferences. Restore only after explicit workspace opening; no resource probing. Clear history without touching targets. Separate local preferences from workspace configuration; no secrets in settings/logs. Upgrades must preserve data.

## 6. Data model and logical hierarchy

Workspace > project > arbitrarily nested subprojects > tasks > steps. Self-referencing projects; reject cycles; stable IDs. Tasks may be projectless. Physical subproject paths can be nested or independent; logical parent does not imply directory containment/authorization.

Relational schema, foreign keys (enable in SQLite), transactions, indexes, uniqueness and migrations. Add entities as needed: Workspace, Person, Project, ProjectMember, Task, TaskMember, Step, Category, WorkType, Subject, Tag/associations, WorkflowDefinition/Version, StageDefinition/Instance, Transition, Gate, Deliverable, CustomFieldDefinition/Value, Dependency, Milestone, ScheduleBaseline, ProgressHistory, DeadlineHistory, Comment, FollowUp, Notification/Rule, StorageRoot, RootMapping, Resource/Association, FolderTemplate, WorkflowTemplate, SavedView, ChartConfiguration, ReportTemplate, Review/Snapshot/Attachment, EmailTemplate/Queue/History, FileOperationJournal, AuditLog, WorkspaceSetting. Authentication entities optional later. Document schema, constraints, indexes and invariants. Parameterized queries; no unsafe deserialization.

## 7. Projects and subprojects

Fields: permanent ID, name, short explanation, detailed description/objectives, parent, category, work type, subject/sub-subject, leader, multiple participants/roles, priority/status, lifecycle stage, planned start, original/current deadline, forecast/actual completion, calculated progress, optional planned/actual budget and effort, tags, notes/comments, related projects, resources, optional managed folder/template, history. Create/edit/rename/duplicate/archive/restore/reparent, transfer tasks, reclassify, assign/remove people, delete metadata with confirmation. Prefer archive for history. Logical changes never automatically rename/move/delete physical files; separate previewed action.

## 8. Classification and people

Independent user-defined categories (R&D, development, experiments, computation, purchasing, equipment, maintenance, administration, documentation, meetings, training, personal, other), work types, subjects/nested sub-subjects, tags, priorities, status labels mapped to stable lifecycle semantics. A purchasing task in an R&D project remains Purchasing. Rename/archive without breaking records. Work types are extensible workflow definitions, not just labels (see dedicated section).

Person: ID, name, email/contact, department, role, active/inactive, notes, notification preferences. Many-to-many project and task assignments; primary leader/owner plus collaborators, reviewers, observers. Membership is not an access permission. No login required to be tracked: one standalone manager can manage colleagues' work. Person pages distinguish owned/collaborative tasks and show projects, progress, workload, deadlines and follow-ups. No punitive employee ranking.

## 9. Tasks and steps

Task: stable ID, title, short/full description, optional project/subproject, category/work type/subject/sub-subject, primary owner/collaborators, priority, execution state and independent workflow stage, planned start, baseline/current due, forecast/actual completion, estimated duration/effort and actual hours, dynamic steps, dependencies, recurrence, optional managed folder/resources, tags/comments/notes, follow-ups/history. Support type-specific fields and stage definitions. Execution states: not started, in progress, waiting, blocked, on hold, completed, cancelled, archived. Overdue, delayed and at risk are separate derived conditions.

Quick-add (minimal fields), full edit, duplicate, bulk edit, search, safe inline editing, transfer, context menu, templates and archive/restore. No lengthy mandatory form for simple tasks. Steps: stable ID, name, description/order, completion fraction/state, optional positive weight, assignee, dates, dependencies, notes and completion timestamp. Add/remove/reorder unlimited practical steps dynamically, record scope changes and recalculate progress.

## 10. User-defined work types, stages and workflow builder — mandatory core feature

Users must create new task, project and subproject types directly in the Hebrew GUI, without code, configuration editing or rebuilding. No fixed type/stage enum. Distinguish category (classification), type (fields + process), stage (position), execution status, checklist step, milestone and approval gate. Filter each independently. Projects and their tasks may use different workflows; simple tasks may have no stages.

Provide a page "סוגי משימות ותהליכים" with create/duplicate/edit/archive/restore, description, applicable entity, category defaults, color/icon, and linked workflow/folder/report templates. Typed custom fields: text/long text, number/unit, date, Boolean, choice/multichoice, person, resource. Define Hebrew labels/help, defaults, required/optional, choices and validation; generate forms, filters, tables, reports and Excel columns from metadata. Stable IDs, typed values, no user-code execution.

Stage editor: add/rename/reorder/archive stages, description, duration/workday basis, owner/reviewer, steps/tasks, required fields/documents, milestones/dependencies, entry/exit criteria, approval gates, optional stages, allowed transitions, reminders and folder subtemplates. Ordered list plus flowchart preview. Support linear stages, optional/skipped stages, branches, hold, approve/reject, reopen and return for rework; advanced parallel execution later. Transition loops for rework are valid; scheduling dependency cycles are not. Time elapsed never completes a stage. Separate completion, approval and deliverable checks. Show unmet prerequisites; overrides only where configured, with actor/date/reason. No mandatory procurement gates for internal research.

Each new instance has its own stage/step records, dates, assignees, approvals, documents and progress; pin it to a versioned template. Template edits affect new instances by default. Existing instances preserve history; explicit migration preview maps fields/stages, identifies retired/new steps and revised schedules. Archive referenced definitions, don't delete historical work. Local validated template import/export, duplicate handling, no executable content. New-item form: type, description, template/version, dates, participants, optional folder; preview generated stages/tasks/steps/schedule/folders before committing. Report time in stage, approval and deliverable state; never equate stage position with completion percentage.

### Built-in editable example — ניהול ניסויים

Fields: experiment ID, research question, objective/hypothesis, protocol version, samples/materials, variables/conditions, equipment, operator, repetitions, dates, acceptance criteria, raw-data link, results, deviations, conclusions, reviewer. Optional unless configured. Default stages:
1. הגדרת מטרת הניסוי — objective/hypothesis and success criteria.
2. תכנון הניסוי — variables, controls, replicates and plan.
3. הכנות ואישורים — samples, materials, equipment and approvals.
4. כיול ובדיקת מוכנות — calibration and readiness.
5. ביצוע הניסוי — measurements, observations, run logs, deviations.
6. עיבוד וניתוח נתונים — data references, analysis and graphs.
7. אימות ובקרת תוצאות — compare criteria, review, repeat/rework.
8. סיכום ותיעוד — conclusions, report, evidence and closure.

Support multiple/standalone experiments, repeated runs and inconclusive/failed results. Experimental outcome is separate from task completion. Editable stage durations, dependencies, Hebrew checklists and folder template (protocol, raw/processed data, analysis, results, reports). Users can change every field/stage or build entirely new types (simulation, purchasing, development, maintenance, personal). Use one generic engine, not experiment-specific hardcoding; never invent findings/approvals.

## 11. Progress engine

Modes: binary, equal step-based, weighted steps, manual; projects aggregate work. Equal-step progress = 100 * completed applicable steps / total applicable steps: 3/5 = 60%; adding 5 unfinished steps yields 30%. Weighted = 100 * sum(w_i*c_i)/sum(w_i), positive weights, fractions [0,1]. Validate zero denominators; no-step tasks use binary/manual. Label partial completion mode. Default completed tasks = 100%; unfinished step-based tasks derive progress from steps; cancelled tasks excluded from active-work progress; reopen preserves completion history. Validate contradictory status/progress. Empty project = N/A.

Aggregate unique eligible leaf tasks using equal task weights by default, optionally effort/custom weights. No double counting across nested projects or multiple collaborators; do not equally average unequal subprojects unless selected. Distinguish completed task ratio, mean/weighted work progress, milestone and stage completion, estimated remaining effort. A workflow stage is not inherently a percentage; explicitly choose stage-based or task-based progress and avoid double counting. Show denominators. Keep timestamped progress/scope history and immutable finalized review snapshots.

## 12. Dashboard, search, filtering and saved views

Central reusable query/filter layer for lists, dashboards, project/person pages, charts/pivots, calendar, reports/exports. AND across dimensions, normally OR within a multi-selection. Filter/group by person/role, project/subproject and optional descendants, category/work type, workflow template/version/stage, subject/sub-subject, status/priority, progress range, tags, deadlines/follow-ups, year/month, quarter/date interval; type-specific fields where applicable. Distinguish creation, start, baseline/current due, actual completion and active-overlap dates. Month includes year; missing dates explicit. Multi-select, dependent project selectors, text search, clear, saved views/favorites, nested expandable grouping and drill-down.

Selection of a person, project, subproject, R&D, experiment stage or month immediately updates tasks, progress, charts, totals and flags. Saved presets such as "My tasks this week" use Hebrew display labels. Distinct task IDs for totals; overlapping people groups label assignment counts vs distinct task counts. No stale figures on empty results.

## 13. Custom graphs and PivotTable-style analytics

Reusable configurable charts: bar/grouped/stacked, line, pie/donut, scatter, histogram, heatmap, progress, Gantt; X/Y dimensions, series, metric, aggregation (count/distinct count/sum/mean/weighted mean/median/min/max), day/week/month/quarter/year, sort, title, labels, absolute/percent. Save layouts; export graphs/data; drill down to records. Pivot builder with rows/columns/values, filters, totals/subtotals, aggregation and XLSX export; native Excel pivots optional, in-app pivots independent of Office.

Metrics: unique/completed/open tasks, completion rate, weighted progress, milestones/stages, deadlines, schedule deviation, remaining effort, workload, tasks created/completed by period, planned vs actual, follow-ups, optional budget vs expenditure. Include type/stage views, time in stage and blocked approvals if data exists. Define missing estimates/denominators and avoid invented historical data. Coordination, not punitive rankings.

## 14. Calendar, experiments and scheduling

Filterable daily/weekly/monthly/yearly calendars, agenda, timeline, Gantt, personal/team/project/experiment schedules. Configurable workweek/holidays/non-working days; calendar vs workdays; documented date boundaries, local time, zero-duration milestones. Maintain approved baseline/current and forecast separately.

Workflow templates define tasks/steps/stages, durations, dependencies, roles, deliverables, milestones, categories, resource/folder templates. Generate a proposed schedule from start date, parallel/sequential activities, fixed dates, waiting, recurrence and manual overrides; initial finish-to-start dependencies and lags, reject cycles. Add critical path on valid dependency graphs; advanced resource leveling optional. No invented forecasts without required data. On date/duration/dependency edit, compute downstream effects/conflicts and milestone impact, show before/after plus baseline and reasons; approval before major revisions; retain history. Workflow status and dependency schedule are distinct; validate conflicts rather than silently moving dates or marking work done.

## 15. Configurable seven-stage end-to-end project lifecycle

Ship a fully editable seven-stage lifecycle template with Hebrew labels, owners, dates, deliverables, document checklists, dependencies and approval gates; not a universal mandatory/legal process. Users may omit procurement/legal stages for internal work, reorder, repeat, branch or overlap stages where permitted. Explain acronyms in Hebrew; disambiguate RFD discussion vs demo. No automatic vendor contact, disclosure, signing or approval.

1. גילוי ותיאום פנימי — Business Case/Project Charter (problem, ROI, budget, sponsor), PRD/BRD (requirements), RFD/RFC (discussion/comments on architecture, risks, tradeoffs); objectives, scope and internal approval.
2. חקר שוק וסינון ספקים — NDA before authorized disclosure, RFI, RFD (demo), configurable shortlist and demo assessment.
3. מכרז ובחירת ספק — RFP, RFQ, weighted decision matrix (cost, fit, security, timeline; editable criteria/weights); vendor records, submissions/prices/currency, scores/comments, missing-data validation and human selection rationale.
4. ניסויים ואימות — PoC, prototype/MVP, pilot/controlled experiment/A-B test; link experiment instances, hypotheses, acceptance criteria, evidence and go/no-go/repeat decision. No fixed cohort/duration assumption.
5. התקשרות והסדרה משפטית — LOI/MOU, MSA, SOW (deliverables, milestones, acceptance, prices), SLA (service commitments); versions, parties, dates, reviews, obligations. No invented contract terms or legal validity claims.
6. ביצוע, מעקב ובקרה — kickoff, WBS/sprints/tasks, QA, UAT, CR (scope/budget/date), status reports, risk/issues. Change request: impact, justification, decision, approver, baseline revision. Risk: likelihood/impact, mitigation, owner, review date/state. Acceptance evidence distinct from progress.
7. השקה, העברה וסגירה — go-live/cutover (migration/rollback), final sign-off/acceptance certificate, docs/runbooks, handover, retrospective, remaining obligations/lessons. Separate closure approval and archival.

Document checklists include status/version/owner/due date and linked resources; approvals, vendor decisions, risks and changes retain history. Reuse generic workflow/review engine. Lifecycle screen shows current/completed/optional stages, blocked gates, milestones, deliverables and next actions. Data-driven process diagrams with connectors/decision diamonds/loops, stage timeline, optional role swimlanes, PDF/PNG export; WBS/Gantt based on tasks/dependencies. Keep process diagrams distinct from technical architecture.

## 16. Deadline rules, follow-ups and notifications

Maintain original baseline, current approved deadline, forecast and actual completion. Remaining days = current due - today; approved deviation = current - baseline; forecast deviation = forecast - current; actual lateness recorded. Configurable thresholds (default calendar days): >3 remaining normal; 1–3 approaching; 0 today; 1–3 overdue follow-up; >3 overdue extended delay. Forecast exceeds current = at risk; revised date = schedule changed; no deadline = unscheduled; blocked distinct. Workspace/project/task/type overrides with explicit precedence. Suppress ordinary overdue alerts for completed/cancelled/archived tasks, retain history.

Constructive independent follow-ups (never punishment): yellow approaching, orange recently overdue, red extended delay, blue waiting, purple technical block, grey manual, green resolved; use text/icons as well as colors. Record ID, affected task/project/stage, owner, reason/urgency, timestamp, acknowledgment, next check, action, comments, resolution/history. Manual flags; acknowledge, postpone, resolve, reopen; deduplicate generated flags. Examples: equipment unavailable, failed experiment, supplier/dependency delay, missing data, scope change, approval pending.

In-app and optional Windows notifications for assignments, approaching/missed deadlines, completed dependencies/milestones, schedule changes, stage/gate review, follow-ups, weekly/monthly summaries, upcoming reviews. Configurable rules, preferences, deduplication/history. Evaluate only explicitly opened workspaces; catch up on open. No auto-opening closed workspaces or persistent service by default. Unattended operation requires explicit opt-in and approved Windows Task Scheduler/service scoped to a named authorized workspace.

## 17. Physical storage roots and folder templates

Each project/subproject/task/experiment may create a managed folder at chosen path, generate from category/type root + template, link an existing folder unchanged, or use no folder. Multiple resources and independent physical locations; local/removable drives and approved shares. No forced application-directory storage. Local PC paths are not automatically accessible to others.

Configurable named roots and category defaults, e.g. R&D C:/Work/Research, Development D:/Development, Purchasing C:/Work/Purchasing, Personal D:/Personal, Archive D:/Archive; examples only. Per-project/subproject overrides, authorized UNC and per-user/computer root mappings. Managed root ID + relative path; explicit external absolute link when needed. Remapping a root updates resolved paths, not files; it is not synchronization. Confirm and log changes.

Graphical nested folder template editor. Default names in Hebrew (examples): R&D 00_מנהלה, 01_תכנון, 02_ספרות, 03_פרוטוקולים, 04_ניסויים, 05_סימולציות, 06_רכש, 07_דוחות, 08_מצגות, 09_סקירות_מחקר, 10_תוצרים; experiment פרוטוקול, נתונים_גולמיים, נתונים_מעובדים, ניתוח, תוצאות, דוחות; development דרישות, תכן, מימוש, בדיקות, תוצרים; purchasing דרישות, הצעות_מחיר, אישורים, הזמנות, חשבוניות. Computational, administration, maintenance, personal and custom templates. User may choose actual folder names in any language. Preview exact tree/path, confirm creation, validate reserved Windows names, invalid chars, Unicode, length, duplicates, scope and permissions. No overwrite or unrelated traversal; report partial failures and offer retry/repair.

## 18. Resource management and path access rules — critical

Files & Resources tabs: link/unlink, drag/drop, copy path, explicitly open authorized folder/file in Explorer/default app, edit description/type/version, multiple associations, selected scans, review inclusion and broken-path repair. Store references/metadata not large datasets. Managed directories eligible for approved reorganization; external links unchanged by default. Record ID, label, path, kind, description, associations, managed/external, version, author/date, last observed access and report eligibility.

Only access files/network needed by explicit authorized action. Project/dashboard/list display, restored UI state, saved filters and recent paths are inert: no implicit path checks, scans, thumbnails or background validation. No broad C: or network discovery. Explicit scans confined to selected scope; skip restricted children, summarize partial results. Do not follow junctions/symlinks/reparse points by default; prevent boundary escape.

Hebrew states: לא נבדק, זמין לפעולה, קריאה בלבד, הגישה נדחתה, חסר, לא מחובר/לא זמין, נעול, לא ידוע. Last observed state is not current proof. Respect actual Windows ACLs/current identity; parent permission does not imply child permission. No elevation, ownership/ACL change, other credentials or bypass. Handle actual operation errors, not just os.access. No macro/script/embedded-object execution during inspection/reporting; never auto-run executable resources. Explicit Office opening respects existing policy.

Handle PermissionError, FileNotFoundError, OSError/WinError, sharing violations, invalid/read-only paths, disconnected drives, slow SMB, disk shortage and concurrent changes. Blocking I/O off GUI thread; bounded worker queues/wait/retries and cancellation where possible. Windows calls may not cancel immediately: isolate stalled operations, prevent overlapping destructive actions. Failure must not crash/freeze app; preserve stored paths and offer retry/relink.

## 19. Safe relocation and recovery

Optional managed rename/move, project/subproject/task reorganization, reclassification, archive, duplication, root remapping and repair. Logical vs physical moves separate. Preview source/destination, affected references, conflicts and security; confirm before changes. Preserve IDs, assignments, progress, schedules/history; update affected managed descendants only after verified success, not unrelated external links. Metadata deletion preserves files; no silent overwrite/recursive delete.

Validate actual access, containment, Windows names, reparse points, collisions, locked files, disk space and security. Block/defer moves if confidentiality cannot be preserved or verified; cross-volume copy may change ACLs. No ACL changes by default. Handle source changes between check/use.

Filesystem/DB operations are not atomic together: persistent journal with idempotent recovery. Cross-volume move: staged copy without overwrite, verify completeness/content hashes as appropriate and source stability, transactional reference switch, retain original until verified and separately authorized cleanup, record outcome. Failure preserves source and recoverable journal. Test interruption at every boundary. Recovery preview only after workspace opening and explicit resource authorization. Repair externally moved paths by relinking, no automatic discovery guarantee.

## 20. Confidentiality and collaboration boundaries

Authorized metadata access is separate from file access; task/progress/schedule can work when experimental files are inaccessible. Names, paths and reports can themselves be confidential. Local SQLite is readable directly by anyone with OS access: UI permissions are not a security boundary. Separate confidentiality levels into independently protected workspaces. Protect DB, settings/history, logs, backups, reports, caches and temp files; do not leak restricted metadata in exports/errors.

Standalone first; tracking many colleagues does not require their accounts or an internal server. Optional future IT-approved authenticated internal service (FastAPI or equivalent; PostgreSQL or one service owning local SQLite for a small team). Server-side authorization, roles, concurrent edit/version conflict checks, approved endpoints and Windows resource ACLs. No server deployment/listeners/firewall changes without approval; no shared direct SQLite writes. On disconnect prevent unsafe writes; offline synchronization/conflict merging is separate later work.

## 21. Excel import and export

Real XLSX/CSV to explicitly chosen destinations. Export workspace, selected people/projects/subprojects/types/stages/date ranges, filtered views, tasks, pivots/progress/follow-ups. Hebrew RTL worksheet names and headers, Excel Tables, formatting, real dates/numbers, filters, conditional formatting, charts and applied filters/export timestamp. Include task/step IDs, people/assignments, schedule, stages, resources (only authorized), stats and report info. Native Excel PivotTables optional via approved compatible COM. Neutralize formula injection; no unapproved paths.

Import XLSX/CSV: explicit selection, column mapping (Hebrew or other source headers), preview, date/type checks, project/person/type matching, duplicate/conflict handling, controlled create/update, preserve valid IDs, transactional commit, row errors and history. No silent overwrite or formula/macro execution; unavailable cached values not fabricated.

## 22. Reviews, research assessment and document generation

Automatic person/team/project/subproject/experiment/category/purchasing and monthly/quarterly/annual/custom-period reviews. Reuse filters/metrics. Include objectives, completed/open work, progress, schedules/Gantt/milestones, deadline changes, lifecycle stages/gates, results, statistics, issues/resources and editable conclusions. Drafts editable; finalized snapshots preserve data, filters, metric definitions, selected file versions and timestamps. Later edits cannot retroactively alter finalized reviews.

Configurable דמ״ח research review/assessment: official organizational meaning, template and ranking criteria are unknown; do not invent. Define required sections, criteria/scales, reviewers, approval stages, deadlines, files, comments, versions. Suggested sections: background/objectives, methodology, completed work, results, schedule, budget/procurement, challenges/follow-ups, future work, assessment. Python computes objective figures; scientific conclusions/rankings remain human-authored/approved. Same engine supports grants, funding requests, proposals and periodic reviews.

Generate Hebrew XLSX/CSV/DOCX/PDF/PPTX/PNG/offline HTML/ZIP as appropriate, with RTL tables/text, mixed scientific notation and tested real renderings. No online conversion or external assets; Office not needed for core file generation. Optional COM for compatible enhanced formatting/PDF/pivots.

Submission: select scope/period -> retrieve authorized metadata -> metrics -> reports/charts -> select supporting files explicitly -> validate access, recipient, size, completeness -> preview/approval -> finalize snapshot -> prepare email/package. Include review DOCX/PDF, tasks XLSX, Gantt/charts PDF, presentation PPTX, follow-ups, selected supporting documents, attachment manifest (filename/version/size/date/hash as useful). Default Hebrew generated file names; exclude sensitive absolute paths unless authorized. Preserve approved copies/versions when permitted. Never attach entire folders automatically; missing/inaccessible files replaceable/omittable subject to required-document rules; do not claim completeness when required content is absent.

## 23. Office, Outlook and internal communication

Use direct Python Office generation; optional pywin32 COM capability detection only on explicit request. Classic Outlook may support automation; new Outlook not assumed compatible. Exact version/bitness unknown. Reusable Hebrew email templates: assignment, deadline, constructive follow-up, weekly/monthly summary, schedule revision, milestone and דמ״ח. Prepare recipients/subject/body and selected attachments. Default to preview/display draft; no auto-send. Recheck attachments at action time, allow skip/replace if appropriate.

Optional IT-approved internal SMTP/Exchange may work without internet; never invent endpoints/credentials/policy. Secure secrets, approved encryption/authentication/recipients, explicit opt-in, deduplication/queue/bounded retries; no hidden sending. Fallback .eml, copyable body and package when Outlook/mail unavailable. States: prepared, awaiting approval, queued, submitted, failed; actual delivery only with evidence. No external mail API. All UI, generated email defaults and errors in Hebrew.

## 24. Desktop UX and responsiveness

Use Qt model/view, efficient indexed queries and pagination where appropriate. No unnecessary full-memory copies. Slow filesystem I/O, backup, report generation, imports/exports and heavy analytics outside GUI thread; progress/cancel where feasible; safe GUI-thread result delivery, reject stale results after workspace switch, limit workers. Keep Office/Windows responsive on 8 GB. Measure rather than invent benchmarks. Clear Hebrew error messages with useful actions, not raw tracebacks; optional diagnostic details. See mandatory design and localization sections below.

## 25. Mandatory Hebrew localization — entire user-facing application

Mandatory Hebrew from the first release; never ship English UI expecting users to switch languages. All app-controlled visible text: window titles, menus, sidebar, buttons, forms/fields, table headers, statuses, filters, charts, legends/tooltips, calendar/Gantt, template/type/stage editors, empty/help/error/confirmation/permission states, notifications, generated reports/emails, sheet names/headers, default filenames and user guide. No English fallback labels. Prompt, source, internal identifiers, technical diagnostics may be English. Preserve original user text, paths, proper names, equations, scientific notation and recognized acronyms. OS/Office dialogs may follow installed language; localize app-owned dialogs and errors.

Qt RTL layout and Hebrew locale/translations: right sidebar; mirror navigation, breadcrumbs, forms, appropriate arrows, trees, tabs and dialogs. Coherent keyboard/focus/accessibility. Explicit LTR isolation for paths, IDs, emails, units, equations and mixed text; never manually reverse strings. Default dates dd/MM/yyyy, 24-hour local time; canonical data storage, configurable workweek/holidays, Sunday-first default. Central translation catalog/Qt .ts/.qm, stable internal keys, UTF-8 and Hebrew search/sort/copy/paste/file/DB round trips. Local licensed Hebrew fonts with correct shaping and fallback; no online fonts.

Exports: RTL XLSX worksheets, Word bidi paragraphs/tables, PowerPoint Hebrew alignment, PDF correct shaping/bidi and embedded fonts, UTF-8 CSV (optional Excel BOM); Hebrew chart labels, keep numerical/time axes and dependency arrows semantically correct. Verify mixed Hebrew/English and actual Office/PDF rendering; include Hebrew end-user documentation. Localization acceptance tests in every phase.

## 26. Visual design specification — use the supplied reference images

Use supplied images as visual/functional inspiration, not copied brands/assets or architecture mandates (ignore Django/Redis/Celery/React diagram as stack requirement). If images unavailable, this written specification suffices. Build working data-bound widgets, not screenshot mockups.

Original modern desktop Hebrew RTL design: collapsible right sidebar (icons + labels), top toolbar (workspace/project, search, global filters, quick add, notifications/settings), central content, detail/editor drawer or dialog. Neutral surfaces, restrained blue/indigo accent, semantic green/amber/red/blue plus labels/icons. Cards with 6–12 px corners, 4/8/12/16/24 spacing, readable 13–15 px body, 18–24 px headings, 26–32 px KPI; light/dark themes, strong contrast, no gratuitous gradients/animation. Local icons/assets only. Practical dense data, resizable panels, scroll, 1366x768 and 1920x1080 targets, 100–150% DPI tests; no clipped Hebrew. Keyboard and mouse accessibility.

Key screens:
- Launcher: יצירת סביבת עבודה, פתיחת סביבת עבודה, סביבות אחרונות, backup/restore/settings, inert recent paths (לא נבדק).
- Dashboard (לוח בקרה): shared multi-select filters, KPI cards, progress bars, grouped bars/donut, planned-vs-actual, upcoming dates/follow-ups, linked task table; save layout and drill down. Avoid clutter.
- Projects (פרויקטים): expandable tree plus list/tiles, names/descriptions/leaders/members/progress; tabs for tasks/stages/schedule/resources/reviews/history; local initials, no downloaded avatars.
- Tasks (משימות): compact grouped sortable table, reorder columns, expand steps, assignees, type/stage/category/status, dates, priorities, progress; optional Kanban by stage/status with validated moves; quick-add, bulk edit, search/context menus.
- Calendar/Gantt (לוח שנה / גאנט): synchronized tree and timeline, date headers, today marker, day/week/month zoom, progress bars, dependency arrows, milestone diamonds, baseline/current and warnings; drag dates only via revision preview, explicit time direction.
- Workflows (תהליכים): graphical type/stage/field editor, editable ordered list, process diagram with decisions/branches and optional swimlanes, deliverables/approvals, stage overview distinct from work progress. Qt graphics scene or lightweight local equivalent.
- Analytics (ניתוח נתונים): chart controls, pivot rows/columns/values/aggregations, reusable graphs and drill-down/export.
- Resources (קבצים ותיקיות): stored paths, managed/external, access status, explicit link/open/move; no implicit previews/probes.
- Follow-ups (מעקב): reason, status, owner, action/date, acknowledgment/resolution; neutral warnings. Reviews (סקירות ודוחות): select template/scope, preview/edit, choose attachments, validate package, Outlook draft. Settings (הגדרות): roots, types/templates, reminders, theme, backup/security.

Quick-add/progressive disclosure, multi-select, undo where safe, safe drag/drop, confirmation for consequential actions, empty/loading/error/read-only states. Test real desktop usability and RTL each phase. Synthetic demo workspace only explicitly chosen, never inject fake records in real data.

## 27. Database integrity, history, backup and recovery

Audit creation/edit, assignment, status/stage/progress/scope, deadlines/baselines, project transfer, file operations, imports, follow-ups, reviews/submission. Record timestamp, entity ID, actor label, operation, old/new, reason as applicable. Local actor labels not secure authentication; logs not tamper-proof. Minimize sensitive details.

Migrations controlled, pre-migration backup, validate format/schema, transactions/FKs/indexes, integrity checks. Never silently replace a corrupt/incompatible DB. Manual/configurable backups only of opened authorized workspaces and approved destinations; consistent SQLite backup API (not raw live-file copy). Include settings/templates/views/snapshots as appropriate. Large external data separately managed, never copied automatically. Retention, restore preview, explicit restore location, integrity checks and actual restore tests. Protect backups like live data.

## 28. Security and release engineering

No internet, telemetry, external auth/assets/updates, arbitrary code/macro execution, broad scans, unauthorized writes, elevation or credential leaks. Safe YAML/SQL, validated inputs, least privilege, restricted temp/logs; no real organizational data/paths/secrets in fixtures. Approved internal endpoints only. Test unintended network calls. Pinned dependencies/provenance/licenses, SBOM where practical, version/SHA-256, security/deployment/recovery docs; IT controls signing/allowlisting. No claim of vulnerability-free or approved software.

Windows PyInstaller or justified equivalent: --onedir --windowed first, --onefile if policy permits (temp extraction). Bundle runtime, Qt/plugins, SQLite, DLLs, Hebrew fonts/translations, templates and local chart assets. Repeatable build.bat/.spec; target no Python/SQL installation. Writable data outside bundle. Test clean Windows 10 standard-user offline VM/PC, Unicode/RTL, create/open/export/backup, Office and upgrade. Non-Windows build environment: scripts and pending validation, never label Linux build Windows EXE.

## 29. Suggested repository structure

Lean, create modules when needed: main.py, config.yaml, requirements.txt/lock, README, CHANGELOG, run.bat, build.bat/build_onefile.bat; database/ (connection, models, queries, migrations); core/ (workspace, project, task, people, workflow, progress, filtering, analytics, schedule, followup, validation); ui/ (launcher, main, dashboard, task/project/team, workflow editor, calendar/Gantt, analytics, resources, reviews/messages, settings, widgets); services/ (filesystem/paths, notifications, Outlook/mail, reporting, Excel, backup/history); templates/ (workflow/project/experiment/folder/report/review/email); assets/ (icons/fonts/styles/translations/local charts); tests/; packaging/ResearchManager.spec; docs/ (architecture, schema, security, recovery, deployment, Hebrew user guide); PROJECT_SPECIFICATION.md, IMPLEMENTATION_STATUS.md, AGENTS.md or CLAUDE.md. No empty scaffolding; venv only for developers.

## 30. Development phases and acceptance gates

0. Inspect repository/environment; specify requirements, schema, workflow/metric semantics, security boundaries, Hebrew design system, tests and dependency compatibility; then implement.
1. Runnable Hebrew RTL PySide6 launcher, inert recents, local settings, explicit create/open/close local SQLite workspace, validation/migrations, backup foundation, safe errors, Windows packaging. Prove no implicit path probes.
2. Projects/subprojects, descriptions, people/multiple assignments, classifications, tasks/steps, progress, basic deadlines/audit. Implement user-defined task/project types, stage editor, typed fields, simple workflow transitions, experiment example and version pinning. Do not defer custom types until after building hardcoded workflows.
3. Storage roots, folder templates, resource links/explicit access, workers, missing paths, safe move preview/journal/recovery; adversarial tests before destructive operations.
4. Global filters/grouping, person/project/month/type/stage views, saved views, dashboard/custom charts/pivots, Excel import/export. MVP = 1–4: genuinely usable with Hebrew UI, custom types and safe folder management, backup and build scripts; no fictional data in real workspaces.
5. Calendar, workflow templates and lifecycle gates, experiment scheduling, Gantt, dependencies, working days, baselines/revision/critical path, process diagram and optional stages of procurement lifecycle.
6. Follow-ups, flags, configurable deadlines, notifications, acknowledgment/history/dedup, optional approved unattended scheduling.
7. Review pages, דמ״ח/assessment templates, Office/PDF reports, snapshots, manifests/packages and lifecycle deliverable checklists.
8. Outlook drafts, email templates, fallback and optional IT-approved internal mail; no auto-send by default.
9. Optional approved collaborative service; not a standalone prerequisite.
10. Full functional/security/RTL/clean Windows 10/performance/offline/recovery release checks, docs/integrity manifest. Test and package throughout, not just at final phase.

## 31. Required tests

Use pytest/Qt tests and actual Windows integration tests; synthetic temporary workspaces, simulated failures, no real restricted directories. Label mock vs real outcomes.
- Workspace: explicit create/open/close, independent DBs, inert recents including dialogs/icons, unreachable share responsiveness, no replace of corrupt/existing DB, read-only no writes, reject unsafe network DB, settings/upgrade/backup/restore.
- Core: nested projects/cycle rejection, multiple members, stable IDs, projectless tasks, independent classification, archive/restore, history.
- Workflow: create new type, fields and stages entirely via GUI; rename/reorder/add/archive, required fields/gates, optional skip, invalid transition, template edits preserve instances, version migration preview/history, experiment schedules/branches, type/stage filters/export, simple tasks without stages.
- Progress: 3/5=60%, add 5=>30%; weighted/partial/manual/binary/no-step, invalid weights, cancelled, empty=N/A, status consistency, distinct tasks, history/snapshots.
- Analytics: combined person/project/category/month-year/type/stage, owner vs collaborator, descendants, active overlap vs due/completed, distinct/pivot totals, saved views, matching report/export, empty data.
- Schedule: parallel/sequential/cyclic graphs, workdays/holidays/boundaries, milestones, baseline/current/forecast/actual, revision preview/critical path; no silent approval/reschedule. Follow-ups: threshold boundaries, dedup, completed/cancelled suppression, acknowledge/postpone/resolve, no closed-workspace checks.
- Files: explicit root/template, relative/absolute mapping, Hebrew paths, denied/read-only/missing/disconnected/locked, collisions, reparse escape, disk shortage, source changes, interrupted cross-volume journal recovery, preserve external links; no unapproved scans/ACL changes/overwrites/deletes or GUI freeze/retry loops.
- Reports/mail: real XLSX/DOCX/PDF/PPTX, import mapping/conflicts, formula injection, metric agreement, missing attachments, permission-safe snapshots, on-demand Outlook, draft vs sent, fallback, no auto-send, approved endpoints.
- Hebrew: all app-owned visible text/artifacts, RTL screenshots, keyboard/focus, DPI/resize/light/dark, mixed paths/numbers/acronyms, no English fallback, Unicode round-trip/search; visual Office/PDF check.
- Deployment: Windows 10 clean standard-user offline machine without Python/SQL, launch/create/open/export/backup/restore, 8 GB responsiveness, resources bundled, no external requests, Office compatibility and upgrade preservation. Record versions/outcomes; never fabricate.

## 32. Implementation workflow and deliverables

Inspect repo/environment, preserve useful code; maintain PROJECT_SPECIFICATION.md, IMPLEMENTATION_STATUS.md (checkpoint, decisions, tests, blockers). Implement next functional phase, test/fix, update docs, leave runnable with exact run/build commands. No plan-only response, fake features or hidden placeholders. Mark incomplete/unverified; reversible defaults, ask only on genuine blockers. No destructive user/system changes without approval; synthetic demos opt-in. At session limits leave verified checkpoint and remaining work.

Deliver source, GUI, schema/migrations, pinned dependencies/settings/templates, tests, Windows scripts/.spec, portable EXE and onefile if actually built/approved, Hebrew user/deployment guide, architecture/security/recovery docs, checksums/licenses/SBOM/status. Unknowns: Windows edition/build/x64, Office/Outlook/version/bitness, signing/allowlist, approved paths/endpoints/internal mail, unattended work, confidentiality, דמ״ח rubric, backups/collaboration. Do not invent; proceed standalone.

## 33. Non-negotiable final invariants

Local Windows 10 EXE without Python/SQL installation; offline core; Hebrew-only user-facing program with RTL; customizable task/project types, stages and workflow templates; user-selected independent workspaces/paths; explicit opening, inert remembered paths, no automatic resource/network scanning; respect ACLs and confidential metadata; handle denied/unavailable resources safely; confirm/recover physical changes; consistent calculations; constructive follow-ups; preserve history/backups; optional Office and internal server; no AI; readable code and evidence-based test claims.

BEGIN IMPLEMENTATION NOW. Inspect repo, update specification/status, implement Hebrew RTL launcher, inert recents, settings, SQLite create/open/close, backup and initial EXE build setup. Test and proceed through phases. Prioritize the real standalone MVP; do not substitute a plan for implementation.
