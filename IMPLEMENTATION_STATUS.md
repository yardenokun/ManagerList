# Implementation status

Last updated at checkpoint CP1 (Phase 1). "Verified" means an automated test or a recorded manual check ran and
passed on the development machine (Windows 11 Home, **not** the Windows 10 target). Nothing below is claimed beyond that.

## Phase status
| Phase | State |
|---|---|
| 0 Environment, spike, scaffolding | Done |
| 1 Launcher, settings, SQLite create/open/close, backup, EXE build | **Done and verified** (details below) |
| 2 Work model, custom types and workflows | Not started |
| 3 Storage and resources | Not started |
| 4 Views, dashboard, analytics, Excel | Not started |
| 5–10 | Not started (roadmap only) |

## Verified in Phase 1
Automated: 431 tests (`uv run pytest`), ruff clean.
| Requirement | Evidence |
|---|---|
| Launch starts at a neutral selector; recents never probed (no stat/open/resolve/enumerate/thumbnail; unreachable UNC does not delay start; no workers/threads; no completer/file-model/watcher objects) | `test_recents_inert.py` (audit hook + patched os/ntpath/nt probes, positive controls, <1.5 s with `\\192.0.2.1`), `test_static_bans.py` |
| Open never creates/replaces a DB; refuses foreign/corrupt/newer/tampered files unchanged | `test_workspace_create_open.py`, `test_flows.py` |
| Read-only = no writes (hash, mtime, directory listing unchanged; no lock/journal/backup/audit) | `test_workspace_create_open.py`, `test_flows.py::test_read_only_open_changes_nothing_on_disk` |
| Second writer is offered read-only; lock released on close/quit | `test_flows.py` |
| Create is atomic and never overwrites; hot-journal and newer-schema handling; mandatory pre-migration backup | `test_workspace_create_open.py` |
| Backup/restore/duplicate/import: verified copies, never overwrite, new identity where required, snapshot banner | `test_backup_restore.py`, `test_flows.py` |
| Path classification (UNC, mapped, sync folders, device/relative paths, Hebrew/`#`/`%` names) | `test_pathsafety.py` (mocked Windows APIs; see pending) |
| Settings: atomic write, corrupt-file recovery, history clearing | `test_settings.py` |
| Hebrew-only text on every screen/dialog/menu; RTL everywhere; screen registry coverage enforced | `test_ui_l10n.py`, `test_i18n_catalog.py`, `test_qt_gap_translations.py` |
| No clipped text at 1366×768 and minimum sizes, 100/125/150 % scale, light and dark (offscreen render) | `test_ui_dpi.py` + screenshots reviewed by hand (RTL layout, sidebar on the right, mixed paths) |
| Worker hub: stale results dropped, cancel, exclusive keys, GUI-thread delivery, Qt thread-affinity regression | `test_workers.py` |
| No network access by tests or product | autouse audit-hook guard; `--self-test` asserts no network modules imported |
| Packaged EXE: starts to the launcher, responsive, closes cleanly; `--self-test` passes (`frozen=True`) | manual launch with redirected app data + `build_check.py` + self-test report |
| Bundle audit: qwindows, SQLite, Qt Hebrew translation, fonts, icons present; Qt6Network, ssl, Charts/Graphs, QML, WebEngine, Tk absent | `packaging/build_check.py` (also writes `dist/SHA256SUMS.txt`) |

## Schema foundation (Phase 2, migrations m0002/m0003)
Verified by `tests/test_db_foundation.py` (pragma on every connection path, REPLACE refused with the pragma on and off,
version-lock matrix, delete guards, key alphabets, `finalize` atomicity, backup-name collisions, strict dates) and by the
adversarial schema suites `test_schema_work.py`, `test_schema_workflow.py`, `test_schema_migration.py` (every earlier
`test_BUG_*` now passes and was renamed). Two further attack reviews are folded in: `test_schema_hardening_attack_a.py` /
`_b.py` (every `test_HOLE_*` that was fixed is now `test_*`), `test_schema_hardening_fixes.py` (structural sweep of all 30
id tables: positive frozen ids; deferred-FK late-parent checks; latest-migration licence; strict canonical timestamps;
NUL-safe JSON; audit_log validation; idempotent SQL on rows with history) and `test_schema_hardening_limits.py` (proofs
of what a trigger cannot see: the conflict clause, and delete triggers under `recursive_triggers=OFF`). Decisions and what
is deliberately not enforced: PROJECT_SPECIFICATION 6b.
Known open items, each pinned by a test: five `test_HOLE_*` in `test_schema_hardening_attack_a.py` stay red on purpose
(task/project REPLACE-by-uid with `recursive_triggers=OFF`, and the step-template weight bound): fixing the first needs an
insert-side guard that also breaks `INSERT OR IGNORE`/upsert of rows with history, and the second contradicts tests that
pin an unbounded template weight (measurements in `test_schema_hardening_limits.py`). A foreign tool with the pragmas off
can still REPLACE a mutable row by uid; a single-statement swap of a parent and its child is not expressible.
Not verified: migration of a large real-world database (only synthetic v1/v2 fixtures), and the workflow engine itself
(instances/gates are only exercised through raw SQL, no service writes them yet).

Bug found and fixed while testing: per-job Qt signal objects were destroyed on pool threads (crash); see CLAUDE.md.

## Not verified / pending (do not assume these work)
- **Clean Windows 10 machine**: the EXE has only been run on the Windows 11 development PC. No Hyper-V/Sandbox is
  available here. Windows 10 deployment is **pending**; the VC++ runtime requirement on a clean machine is untested.
- **Real network behavior**: SMB shares, mapped drives, DFS, subst and USB/removable volumes are tested with mocked
  `QueryDosDeviceW`/`GetDriveTypeW` and an unroutable UNC address only, not with real network drives.
- **OneDrive/Dropbox detection** is tested against synthetic sync roots (environment variables, registry stubs);
  not against live sync clients or placeholder (cloud-only) files.
- **Real displays**: scaling was checked with `QT_SCALE_FACTOR` on an offscreen platform, not on physical
  125/150 % monitors or multi-monitor setups. Native Windows file dialogs are replaced by test doubles.
- **Accessibility** (screen readers, keyboard-only walkthrough, high-contrast mode) has not been tested.
- **Code signing**: the EXE is unsigned; SmartScreen/antivirus warnings (PyInstaller false positives) are likely.
- **Performance at scale** (thousands of tasks) — nothing built yet to measure.
- SBOM (CycloneDX) and a user guide in Hebrew are planned for Phase 4; license files for fonts/icons are bundled.
- Phases 2–10 are unimplemented; the sidebar currently has only the overview page.
