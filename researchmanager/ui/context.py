"""What every page of an open workspace shares: the repository, the filters and the cached task rows."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtWidgets import QDialog

from researchmanager import logic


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
    change).
    """

    data_changed = Signal()

    def __init__(self, workspace, parent: QObject | None = None):
        super().__init__(parent)
        self.workspace = workspace
        self.repo = workspace.repo
        self.filters = FilterState(self)
        self._today: date | None = None
        self._rows: list[logic.TaskRow] | None = None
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
        """Every task including archived ones, with derived fields; cached until the data changes. Do not modify."""
        if self._rows is None:
            self._rows = self.repo.all_tasks(self.today(), self.repo.warn_days())
        return self._rows

    def filtered(self, include_archived: bool = False) -> list[logic.TaskRow]:
        """The tasks that match the shared filters."""
        return logic.apply_filters(self.tasks(), self.filters.value, include_archived)

    def refresh(self) -> None:
        """Drops the cached rows and tells the pages to redraw."""
        self._soon.stop()
        self._rows = None
        self.data_changed.emit()

    def edit_task(self, task_id: int | None = None, parent=None) -> bool:
        """Opens the task dialog (new task when task_id is None). True when the task was saved."""
        from researchmanager.ui.task_dialog import TaskDialog

        return TaskDialog(self, task_id, parent).exec() == QDialog.DialogCode.Accepted

    def _repo_changed(self) -> None:
        self._rows = None  # at once: a read right after a write must see the new data
        self.workspace.mark_workbook_stale()
        self._soon.start(0)  # the pages are told once per event-loop turn

    def _arm_midnight(self) -> None:
        now = datetime.now()
        tomorrow = datetime.combine(now.date() + timedelta(days=1), time.min)
        self._midnight.start(int((tomorrow - now).total_seconds() * 1000) + 1000)

    def _new_day(self) -> None:
        self._arm_midnight()
        self.refresh()
