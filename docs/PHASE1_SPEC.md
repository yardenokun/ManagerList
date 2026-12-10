# ResearchManager — Clean Restart and Phase 1 Implementation

(The user's specification, kept verbatim. It replaces every earlier specification. The first implementation is
archived as git tag `legacy-v1` and in `..\TheTaskManager_legacy_v1` — reference only.)

## 1. Restart the project

The existing implementation has become too large, complicated and unnecessarily ambitious.

I want to restart the application from the beginning, using a much simpler, cleaner and more controlled development approach.

Do not attempt to repair the entire previous implementation or continue expanding its architecture.

Instead:

- Preserve the previous implementation separately as a reference or backup.
- Preserve all existing user data.
- Create a clean implementation.
- Reuse individual components only if they are genuinely useful, simple, reliable and compatible with the new requirements.
- Do not inherit unnecessary abstractions, dependencies, database tables or architectural decisions from the previous implementation.
- Do not implement functionality merely because it appeared in an earlier specification.

The objective is to build a small, professional and functional application first, and expand it gradually in subsequent approved phases.

## 2. General project vision

ResearchManager will eventually become a comprehensive local project and task management application for managing research, engineering, experiments, purchasing, organizational responsibilities and personal tasks.

The long-term objective is to combine:

- Task and project management.
- Organizational management.
- Excel PivotTable-style filtering.
- Interactive dashboards.
- Progress tracking.
- Scheduling.
- File and folder management.
- Reports and research reviews.

However, these are long-term objectives, not instructions to implement everything now.

**Only implement Phase 1, as defined below.**

## 3. Mandatory target environment

The application must support:

- Windows 10, 64-bit.
- Windows 11, 64-bit.
- Standard x86-64 processors.
- Computers with 8–16 GB RAM.
- Computers without dedicated GPUs.
- Restricted organizational computers.
- Computers without internet connectivity.
- Standard Windows user permissions.

There is no requirement to support 32-bit operating systems or ARM processors.

Microsoft Office is available on the destination computer.

However, the destination computer may not have:

- Python.
- pip.
- Conda.
- SQL Server.
- MySQL.
- PostgreSQL.
- SQLite software.
- Node.js.
- npm.
- Qt.
- Visual Studio.
- C/C++ compilers.
- Additional runtime packages.
- Development tools.

The user cannot independently install additional software or missing dependencies on the destination computer.

## 4. Mandatory executable compilation and packaging

This requirement applies to every implementation phase and release.

Python is the primary development language.

JavaScript, HTML and CSS may be used where they provide a genuine benefit to the interface or visualizations.

Nevertheless, the final application must be compiled or packaged into a self-contained Windows x64 executable.

Use PyInstaller, Nuitka or a justified equivalent.

The preferred final deliverable is:

`ResearchManager.exe`

The executable must include all necessary components, including:

- Python runtime.
- Embedded SQLite database engine.
- Graphical interface libraries.
- Native DLL dependencies.
- Required runtime libraries.
- Qt plugins, if applicable.
- JavaScript and CSS assets, if applicable.
- Visualization libraries.
- Icons.
- Fonts where necessary.
- Hebrew interface resources.
- Excel import and export libraries.

Everything required to run the application must be prepared on the development computer.

The destination computer must not need to install or download anything.

A single executable is preferred. A self-contained portable directory containing the executable and bundled dependencies is acceptable only when justified and approved by the user.

Do not require an external browser server, Node.js installation, database service or Python environment.

Do not use external CDNs.

Select and pin dependency versions that are compatible with both Windows 10 and Windows 11 x64.

The executable must be tested on clean, compatible Windows installations without Python, SQL software or development tools.

If the current development environment cannot produce a Windows executable, explicitly identify this limitation and provide a reproducible Windows build configuration. Do not claim that compilation or Windows testing has been completed when it has not.

Running a Python script successfully is not sufficient to satisfy the deployment requirement.

## 5. Local-only operation

The application must operate locally.

Do not implement:

- Cloud services.
- Internet-dependent functionality.
- External authentication.
- Telemetry.
- Online databases.
- External APIs.
- Automatic online updates.
- Internal application servers.
- Multi-user synchronization.

Use embedded SQLite for structured local storage.

The application should create its database automatically without requiring a separately installed SQL engine.

The executable, application preferences, workspace database and project folders must remain independent.

Replacing the executable with an updated version must not erase user data.

## 6. Hebrew interface

The entire user-facing application must be in Hebrew.

The source code, technical documentation and development instructions may remain in English.

Implement proper right-to-left layout.

Hebrew requirements apply to:

- Windows and dialogs.
- Navigation.
- Buttons.
- Menus.
- Forms.
- Table headers.
- Graph labels and legends.
- Settings.
- Notifications.
- Error messages.
- Status labels.
- Priorities.
- Excel worksheets and column names.

Support mixed Hebrew and English text, including technical terminology, scientific expressions, names, numerical values and Windows paths.

Use professional and natural Hebrew.

Do not manually reverse Hebrew strings.

The navigation sidebar should be positioned on the right-hand side.

## 7. Development approach

Keep the implementation simple.

Prefer:

- Python.
- PySide6 or another justified Windows-compatible desktop GUI framework.
- Embedded SQLite.
- openpyxl for Excel integration.
- Lightweight, locally bundled charting.
- A small number of cohesive Python modules.

JavaScript may be used if it meaningfully improves the interface.

Avoid:

- Microservices.
- Unnecessary web servers.
- Excessive object-oriented architecture.
- Complicated dependency injection.
- Unnecessary abstraction layers.
- Large numbers of Python files.
- Unused database tables.
- Empty modules for future functionality.
- Placeholder pages.
- Unnecessary dependencies.
- Premature optimization.

Only introduce architectural complexity when it solves an actual problem in the current phase.

The source code should remain understandable to a scientist or engineer familiar with Python.

---

# PHASE 1 — Initial dashboard and basic task management

## 8. Workspace launcher

When the application starts, display a simple Hebrew workspace launcher.

Provide:

- יצירת סביבת עבודה חדשה
- פתיחת סביבת עבודה קיימת
- סביבות עבודה אחרונות
- ייבוא פרויקט

The user chooses where the workspace is created.

The application must remember previous workspace locations, but must never automatically open or inspect them.

Do not:

- Automatically load the previous workspace.
- Automatically check remembered network paths.
- Automatically scan folders.
- Automatically access linked project resources.

Only attempt access when the user explicitly selects a workspace or resource.

Handle missing, restricted and disconnected folders without crashing or freezing the application.

## 9. Local workspace storage

Each workspace should have a simple directory structure containing:

- A local SQLite database.
- An Excel workbook containing management information.
- Workspace-specific settings.
- A backup location.

Use SQLite as the authoritative source of task data.

The Excel workbook must remain a normal, accessible XLSX file.

Allow explicit Excel refresh, import and export.

Do not silently overwrite externally modified Excel data.

If the Excel file is locked because it is open in Microsoft Excel, preserve the database changes and notify the user that the workbook requires refreshing.

Do not implement direct simultaneous SQLite editing across network shares.

## 10. Initial application navigation

Implement only three main application pages:

1. לוח בקרה
2. משימות
3. הגדרות

Provide an option to close the workspace and return to the workspace launcher.

Do not create additional pages for future phases.

## 11. Main dashboard

The dashboard is the primary objective of this phase.

Design a professional, modern, compact management interface inspired by the previously supplied reference images.

Include:

### Header

- Workspace name.
- Current date.
- Search.
- Prominent הוספת משימה button.
- Import and export actions.

### Global filters

Allow filtering by:

- ענף
- מחלקה
- קבוצה
- אחראי משימה
- נותן המשימה
- סוג משימה
- נושא
- תת־נושא
- פרויקט
- סטטוס
- עדיפות
- חודש ושנה
- טווח תאריכים

Support combinations of filters.

Include an easy way to reset all filters.

All dashboard components must respond consistently to the current filters.

### Summary cards

Display:

- סך המשימות
- משימות שהושלמו
- משימות בתהליך
- משימות שטרם החלו
- משימות שמועד היעד שלהן קרוב
- משימות באיחור

Also display the overall task completion rate.

Execution status and deadline status are separate concepts. An ongoing task can also be overdue.

### Interactive distribution chart

Display a prominent pie or donut chart.

Provide a grouping selector called התפלגות לפי.

Allow grouping by:

- Branch.
- Department.
- Group.
- Responsible person.
- Task issuer.
- Task type.
- Subject.
- Sub-subject.
- Project.
- Status.
- Priority.

The grouping selection and global filters must be independent.

For example, the user can filter to a specific department and view the distribution of tasks by person within that department.

Show:

- Task counts.
- Percentages.
- Category labels.
- Legend.
- Total matching tasks.

Do not double-count tasks with multiple collaborators. Use the primary responsible person for mutually exclusive person-based distribution.

### Urgent tasks panel

Display a compact panel called משימות דחופות.

Show the most urgent unfinished tasks according to the current filters.

Each item should display:

- Task name.
- Responsible person.
- Priority.
- Deadline.
- Remaining or overdue days.
- Deadline status.

Clicking an item should open the task details.

The ordering must follow configurable priority rules.

### Compact task table

Include a compact, scrollable task table directly on the dashboard.

Allow the user to open the full task table from the navigation sidebar.

All dashboard data must originate from the actual saved task records.

Do not use hardcoded statistics.

## 12. Add task panel

Clicking הוספת משימה must open a separate dialog or side panel.

Include:

### General information

- שם המשימה
- תיאור המשימה
- סוג משימה
- נושא
- תת־נושא
- פרויקט

### Responsibility

- נותן המשימה
- אחראי משימה
- משתתפים נוספים
- ענף
- מחלקה
- קבוצה

The task issuer and responsible person must be independent fields.

### Dates

- תאריך קבלת המשימה
- תאריך התחלה
- מועד יעד מקורי
- מועד יעד נוכחי
- תאריך השלמה

### Additional information

- עדיפות
- סטטוס
- שלבי ביצוע
- הערות
- תיקייה משויכת

Provide:

- שמירה
- שמירה והוספת משימה נוספת
- ביטול

Keep essential task creation simple.

Do not force the user to fill every optional field.

After saving a task, refresh the dashboard, chart, statistics, urgent tasks and task table.

## 13. Organizational structure

Allow users to define:

- Branches.
- Departments.
- Groups.
- People.

Organizational levels should be optional.

Allow people to be assigned to relevant organizational units.

Support multiple participants in a task, while maintaining an optional primary responsible person.

A person does not need to have an application account.

People and organizational units must be editable through Settings.

Do not hardcode organizational names.

## 14. Custom task types and execution steps

Allow users to create, edit and archive their own task types.

Suggested starter types:

- משימה כללית
- מחקר ופיתוח
- ניהול ניסויים
- פיתוח הנדסי
- מחקר חישובי
- רכש
- תחזוקה
- מנהלה
- תיעוד ודוחות
- משימה אישית

These are editable defaults.

Allow each task type to have an optional ordered list of default execution steps.

For example, ניהול ניסויים:

1. הגדרת מטרת הניסוי
2. תכנון הניסוי
3. הכנות
4. ביצוע הניסוי
5. ניתוח תוצאות
6. סיכום ותיעוד

When creating a new task, allow its default steps to be copied into that task.

Allow users to add, remove, edit, reorder and complete individual steps.

Do not modify existing task steps when a default template changes.

Calculate progress as:

Progress = completed steps / total steps × 100.

For tasks without steps, use binary completion.

Do not implement advanced workflow engines, branching processes, approval systems or complex scheduling yet.

## 15. Task statuses and traffic-light indicators

Provide editable execution statuses, initially including:

- טרם החל
- בתהליך
- ממתין
- מעוכב
- הושלם
- בוטל

Separately calculate deadline conditions.

Default deadline colors:

- Green: within schedule.
- Yellow: approaching deadline.
- Red: overdue and unfinished.
- Grey: no deadline.

Default warning threshold: three days before the deadline.

Allow the threshold to be changed in Settings.

Always include text labels alongside colors.

Completed and cancelled tasks must not continue generating ordinary overdue warnings.

Preserve the original deadline when the current deadline is revised.

Deadline warnings are for constructive follow-up, not employee punishment.

## 16. Configurable priorities and urgency rules

Allow users to create, rename, reorder and archive priority levels.

Suggested defaults:

- קריטית
- גבוהה
- רגילה
- נמוכה

Allow the user to define the sorting order for urgent tasks.

Available sorting criteria may include:

- Manual priority.
- Overdue condition.
- Number of overdue days.
- Days remaining.
- Task creation date.
- Execution status.

Use transparent, deterministic sorting.

Do not implement a complicated scoring algorithm.

## 17. Full task table

Provide a dedicated task page with a sortable and searchable table.

Include relevant columns:

- מספר משימה
- שם המשימה
- סוג משימה
- נושא
- נותן המשימה
- אחראי משימה
- ענף
- מחלקה
- קבוצה
- מועד יעד
- ימים שנותרו
- עדיפות
- סטטוס
- התקדמות
- מצב מועד יעד

Support:

- Task creation.
- Task editing.
- Sorting.
- Searching.
- Filtering.
- Marking tasks as completed.
- Archiving.
- Configurable visible columns.
- Opening linked folders explicitly.
- Exporting filtered tasks.

Keep the table practical and readable.

## 18. Settings

Create one organized settings page.

Include sections for:

- מבנה ארגוני
- אנשים
- פרויקטים
- סוגי משימות
- שלבי ברירת מחדל
- נושאים ותתי־נושאים
- סטטוסים
- סדרי עדיפויות
- כללי דחיפות
- התראות ומועדי יעד
- נתיבים ותיקיות
- תצוגה

Users must be able to configure the application without modifying Python code or configuration files manually.

Persist all settings.

## 19. Excel import and export

Generate real XLSX files.

Support:

- Exporting all tasks.
- Exporting filtered tasks.
- Refreshing the workspace workbook.
- Importing an existing Excel task list.
- Importing a project and its tasks using a documented Excel template.

Before importing:

1. Show a preview.
2. Validate the information.
3. Allow column mapping where necessary.
4. Identify potential duplicates.
5. Request approval.

Do not silently overwrite existing records.

Use Hebrew worksheet names and column headers.

Do not attempt to support every possible third-party project format in this phase.

## 20. Filesystem and permissions

Allow users to associate tasks and projects with explicitly selected folders.

Respect existing Windows permissions.

Never:

- Bypass access controls.
- Elevate privileges to overcome access restrictions.
- Change directory permissions.
- Automatically scan the entire computer.
- Automatically inspect linked network folders.
- Automatically open remembered project locations.

An inaccessible resource must not prevent access to otherwise authorized task information.

Run potentially slow filesystem operations outside the main GUI thread.

Do not implement automatic physical folder relocation during this phase.

## 21. Visual design

Use a clean professional management dashboard aesthetic.

Design requirements:

- Hebrew RTL interface.
- Right-hand navigation sidebar.
- Compact summary cards.
- Modern typography.
- Consistent spacing.
- Clear progress bars.
- Interactive donut chart.
- Compact urgent-task panel.
- Readable task table.
- Restrained use of color.
- Green, yellow and red deadline indicators.
- Clear primary action buttons.
- Light theme as the initial default.

Design for common Windows desktop resolutions, including 1366×768 and 1920×1080.

Avoid excessive animations, decorative graphics and unnecessary complexity.

The application should look like professional management software rather than a basic Python demonstration.

Use the previously supplied visual references as inspiration, not as assets to copy directly.

---

# IMPLEMENTATION BOUNDARIES

## 22. Do not implement additional phases

The following features are explicitly outside the current scope:

- AI or LLMs.
- Outlook integration.
- Automatic email sending.
- Advanced Gantt charts.
- Critical Path Method.
- Advanced scheduling.
- Complex workflow engines.
- Approval workflows.
- Vendor management systems.
- Procurement lifecycle management.
- Research review and דמ״ח generation.
- Automatic report packages.
- Advanced document management.
- Automatic folder relocation.
- Internal application servers.
- Shared database synchronization.
- Cloud services.
- Advanced custom graph builders.
- Unrequested modules.

Do not create placeholder pages or empty components for these features.

Do not independently proceed to subsequent development phases.

## 23. Implementation order

Follow this sequence:

1. Preserve the previous implementation.
2. Establish a clean, minimal project structure.
3. Create the Hebrew RTL application shell.
4. Implement the workspace launcher.
5. Implement local SQLite storage.
6. Implement the main dashboard layout.
7. Implement the organizational and classification settings.
8. Implement task creation and editing.
9. Implement global filters.
10. Implement the interactive donut chart.
11. Implement summary statistics.
12. Implement the urgent tasks panel.
13. Implement the full task table.
14. Implement basic execution steps and progress.
15. Implement Excel import and export.
16. Build the standalone Windows x64 executable.
17. Perform functional and compatibility testing.

Keep the application runnable throughout development.

Use fictional data only in an explicitly identified demonstration workspace.

Do not populate real user workspaces with demonstration records.

## 24. Acceptance criteria

Phase 1 is complete only when:

- The application is functional and entirely in Hebrew.
- RTL rendering works correctly.
- Workspace creation and manual opening work.
- Recent locations are remembered without automatic access.
- Tasks can be created, edited and saved.
- Organizational units and people are configurable.
- Task issuers and responsible people are separate.
- Users can create custom task types and execution steps.
- Dashboard filtering works.
- The distribution chart changes according to the selected grouping and filters.
- Summary statistics are calculated from actual records.
- The urgent tasks panel follows configurable sorting rules.
- Deadline indicators function correctly.
- Task progress is calculated correctly.
- Excel import and export work.
- Data persists between sessions.
- Restricted or missing folders are handled safely.
- The application does not require internet access.
- The application does not require an external database service.
- The self-contained Windows x64 executable has been produced, or the exact packaging blocker is explicitly documented.
- Windows 10 and Windows 11 x64 compatibility is tested and documented.
- No Python, SQL software or development tools are required on the destination computer.

Do not fabricate test results.

## 25. Required deliverables

Provide:

- Clean Python source code.
- Dependency manifest with pinned versions.
- Automated tests for essential functionality.
- Reproducible Windows build script.
- Executable packaging configuration.
- ResearchManager.exe when the compatible build environment is available.
- Concise README.
- Known limitations.
- Actual test results.

Record the status of Windows 10 and Windows 11 compatibility separately.

Do not substitute a Python script or build instructions for the required executable deliverable.

## 26. Mandatory stopping point

**Implement Phase 1 only.**

After completing Phase 1:

- Present the implemented functionality.
- Present screenshots of the application.
- Present the executable location and packaging status.
- Present test results.
- List remaining issues.
- Stop development.

Wait for my explicit review and approval before introducing additional features or continuing to another phase.

The objective is to establish a clean, simple and reliable foundation, not to build the entire long-term application at once.

Begin the clean restart and implement Phase 1 now.

---

## Permanent project requirements (stated by the user, apply to all future prompts)

| Requirement | Decision |
|---|---|
| Windows 10 | Mandatory |
| Windows 11 | Mandatory |
| x86-64 | Mandatory |
| 32-bit support | Not required |
| Python development | Yes |
| JavaScript | Optional |
| Standalone .exe | Mandatory |
| Separate Python installation | Prohibited |
| Separate SQL installation | Prohibited |
| Internet dependency | Prohibited |
| Local workspace | Mandatory |
| Hebrew RTL interface | Mandatory |
| AI | Excluded for now |
| Development approach | Incremental |
| Advancement to next phase | Only with the user's approval |

Scope control: the initial dashboard is treated as a small, independent product. Once it works, looks right, and
runs as an executable on Windows 10 and 11, the user decides what to add next.

User note: C or JavaScript may also be used if that speeds things up and gives the same result, as long as the
application is mainly Python and is compiled.
