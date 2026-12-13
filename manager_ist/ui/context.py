"""What every page of an open workspace shares: the repository, the filters and the cached task rows."""

from __future__ import annotations

import contextlib
from datetime import date, datetime, time, timedelta

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtWidgets import QDialog

from manager_ist import logic, org
from manager_ist.repo import UserError


class FilterState(QObject):
    """The filters shared by the dashboard, the task table and the export."""

    changed = Signal()

    def __init__(self, parent: QObject | None = None):
        super().__init__(parent)
        self.value = logic.Filters()

    def set(self, **changes) -> None:
        """Changes some filters (field names of logic.Filters); emits `changed` only when something differs."""
        new = self.value.copy(**changes)
        if new != self.value:
            self.value = new
            self.changed.emit()

    def reset(self) -> None:
        """Removes every filter."""
        if self.value != logic.Filters():
            self.value = logic.Filters()
            self.changed.emit()


class AppContext(QObject):
    """Workspace, repository, shared filters and the task rows, for the pages of one open workspace.

    The cached rows are dropped by every committed write; `data_changed` follows (coalesced: several writes in one
    event-loop turn give one signal). It also fires after refresh() and when midnight passes (deadline states
    change); rows built for an earlier day are never served, even if the midnight timer did not fire (sleep).
    The pages redraw on `data_changed` only while they are visible; a hidden page redraws when it is shown.
    """

    data_changed = Signal()
    prefs_changed = Signal()  # a view preference of workspace.json changed (task columns, chart grouping)

    def __init__(self, workspace, parent: QObject | None = None):
        super().__init__(parent)
        self.workspace = workspace
        self.repo = workspace.repo
        self.filters = FilterState(self)
        self.settings_unlocked = False  # the settings password was typed in this session (see SettingsPage)
        self._today: date | None = None
        self._rows: list[logic.TaskRow] | None = None
        self._rows_day: date | None = None  # the day the cached rows were built for
        self._soon = QTimer(self)  # coalesces the refresh requests of one event-loop turn
        self._soon.setSingleShot(True)
        self._soon.timeout.connect(self.refresh)
        self._midnight = QTimer(self)
        self._midnight.setSingleShot(True)
        self._midnight.timeout.connect(self._new_day)
        self._arm_midnight()
        self.repo.on_change = self._repo_changed

    def today(self) -> date:
        return self._today or date.today()

    def set_today(self, day: date | None) -> None:
        """Pretends it is `day` (None = the real date). For tests."""
        self._today = day
        self.refresh()

    def tasks(self) -> list[logic.TaskRow]:
        """Every task the user may see, archived ones included, with derived fields; cached until the data changes.
        Every page, the search and the exports read their tasks here, so a logged-in user sees what org.py lets him
        see everywhere at once. Do not modify."""
        if self._rows is None or self._rows_day != self.today():
            self._rows_day = self.today()
            self._rows = self.repo.all_tasks(self._rows_day, self.repo.warn_days())
            if self.workspace.user_id is not None:
                self._rows = org.visible_tasks(self.repo, self._rows, self.user)
        return self._rows

    @property
    def user(self) -> org.OrgPerson | None:
        """The logged-in user as the database has him now; None when the workspace has no login."""
        user_id = self.workspace.user_id
        return None if user_id is None else org.get_person(self.repo, user_id)

    def me_person_id(self) -> int | None:
        """The person id of the logged-in user (None: no login): "my tasks" are those of this person."""
        return self.workspace.user_id

    def sees_everything(self) -> bool:
        """False when the logged-in user is shown only some of the tasks: what is written for everybody (the
        workspace workbook) must not be made from that part."""
        user = self.user
        return self.workspace.user_id is None or (user is not None and org.sees_everything(self.repo, user))

    def log_in(self, user_id: int | None) -> None:
        """Another user (None: nobody) is now at the program: every page shows what he may see."""
        self.workspace.user_id = user_id
        self.refresh()

    def filtered(self, include_archived: bool = False) -> list[logic.TaskRow]:
        """The tasks that match the shared filters."""
        return logic.apply_filters(self.tasks(), self.filters.value, include_archived)

    def set_pref(self, key: str, value) -> None:
        """Change a view preference, save it and tell every page that shows it (the pages stay in step).

        Raises UserError when workspace.json cannot be written; the pages follow the new value anyway.
        """
        self.workspace.prefs[key] = value
        try:
            self.workspace.save_prefs()
        finally:
            self.prefs_changed.emit()

    def refresh(self) -> None:
        """Drops the cached rows and tells the pages to redraw."""
        self._soon.stop()
        self._rows = None
        self.data_changed.emit()

    def edit_task(self, task_id: int | None = None, parent=None) -> bool:
        """Opens the task dialog (new task when task_id is None). True when the task was saved."""
        from manager_ist.ui.task_dialog import TaskDialog

        dialog = TaskDialog(self, task_id, parent)
        try:
            return dialog.exec() == QDialog.DialogCode.Accepted
        finally:
            dialog.deleteLater()  # a closed dialog would stay behind, hidden, in its page (346 widgets)

    def next_cycle(self, task_id: int, parent=None) -> bool:
        """The command "למחזור הבא": says what the due date becomes, asks ("ביטול" is the default answer), then moves
        the task one cycle on. True when it was moved; a refusal of the repository is shown and answers False."""
        from manager_ist.ui import widgets

        try:
            before, after = self.repo.cycle_preview(task_id)
            if not widgets.ask(
                parent,
                f"מועד היעד יעבור מ־{logic.fmt_date(before)} ל־{logic.fmt_date(after)}.",
                yes="למחזור הבא",
                no="ביטול",
            ):
                return False
            self.repo.advance_cycle(task_id)
        except UserError as error:
            widgets.error(parent, str(error))
            return False
        return True

    def _repo_changed(self) -> None:
        self._rows = None  # at once: a read right after a write must see the new data
        with contextlib.suppress(UserError):  # workspace.json is only a hint: the committed write must not fail
            self.workspace.mark_workbook_stale()
        self._soon.start(0)  # the pages are told once per event-loop turn

    def _arm_midnight(self) -> None:
        now = datetime.now()
        tomorrow = datetime.combine(now.date() + timedelta(days=1), time.min)
        self._midnight.start(int((tomorrow - now).total_seconds() * 1000) + 1000)

    def _new_day(self) -> None:
        self._arm_midnight()
        self.refresh()
