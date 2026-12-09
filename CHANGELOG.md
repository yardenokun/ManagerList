# Changelog

## 0.1.0 — Phase 1: launcher and workspace foundation (unreleased)
- Hebrew RTL launcher with inert recents, settings (YAML, atomic writes, corrupt-file recovery), light/dark theme.
- SQLite workspace format (`.rmdb`, application id `RMDB`, STRICT tables, append-only audit log, migrations with a
  mandatory pre-migration backup), create/open/close, read-only mode, hot-journal and newer-version handling,
  single-writer lock, local-drive-only path classification.
- Backup (SQLite online backup API, verified), restore, duplicate (new identity), import of a local copy.
- Worker hub (bounded pools, cancellation, stale-result rejection) and busy dialog with cancel/abandon.
- Main window shell with overview page and read-only banner.
- App icon: the supplied helmeted-engineer figure (`packaging/assets/app_icon_source.png`, regenerate `app.ico` with `packaging/make_icon.py`).
- Packaging: PyInstaller one-folder build, bundle audit (`packaging/build_check.py`), `SHA256SUMS.txt`, EXE self-test.
- Tests: 431 (storage, safety, i18n, inert recents, UI flows, localization walker, DPI/clipping, workers, selftest).
