"""FilterState and AppContext: cached rows, shared filters, coalesced refresh, today override, edit_task."""

from __future__ import annotations

import json
import sys
import types
from datetime import date, timedelta

import pytest
from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication, QDialog, QWidget

from manager_ist import logic
from manager_ist.ui.context import AppContext, FilterState

TODAY = date(2026, 12, 10)


def add_task(ctx: AppContext, title: str = "משימה", **data) -> int:
    return ctx.repo.save_task({"title": title, **data}, [], [])


def status_id(ctx: AppContext, kind: str) -> int:
    return next(s["id"] for s in ctx.repo.list_items("status") if s["kind"] == kind)


@pytest.fixture
def signals(qtbot, ctx):
    """Counts the data_changed signals of the context."""
    count = []
    ctx.data_changed.connect(lambda: count.append(1))
    return count


# ------------------------------------------------------------------------------------------ FilterState


def test_filter_state_starts_empty(qapp):
    state = FilterState()
    assert state.value == logic.Filters() and state.value.active_count() == 0


def test_filter_set_changes_and_signals_once(qapp):
    state, seen = FilterState(), []
    state.changed.connect(lambda: seen.append(state.value.copy()))
    state.set(status_id=3, text="שלום")
    assert (state.value.status_id, state.value.text) == (3, "שלום") and len(seen) == 1
    state.set(status_id=3)  # nothing differs: no signal
    state.set()
    assert len(seen) == 1
    state.set(status_id=None)
    assert len(seen) == 2 and state.value.text == "שלום"  # the other filters are kept


def test_filter_set_rejects_unknown_fields(qapp):
    state = FilterState()
    with pytest.raises(TypeError):
        state.set(colour="red")
    assert state.value.active_count() == 0


def test_filter_reset(qapp):
    state, seen = FilterState(), []
    state.changed.connect(lambda: seen.append(1))
    state.reset()  # already empty: no signal
    assert seen == []
    state.set(year=2026, month=12, text="x")
    state.reset()
    assert state.value == logic.Filters() and len(seen) == 2
    state.set(text="   ")  # whitespace only counts as "empty" for the user but is still reset
    state.reset()
    assert state.value.text == ""


# ------------------------------------------------------------------------------------------ rows and cache


def test_new_workspace_has_no_tasks(ctx):
    assert ctx.tasks() == [] and ctx.filtered() == []
    assert ctx.workspace is not None and ctx.repo is ctx.workspace.repo


def test_tasks_are_cached_until_the_data_changes(qtbot, ctx):
    add_task(ctx, "א")
    first = ctx.tasks()
    assert [t.title for t in first] == ["א"] and ctx.tasks() is first  # same list, no second query
    add_task(ctx, "ב")
    assert ctx.tasks() is not first  # dropped at once by the write, not one event-loop turn later
    assert sorted(t.title for t in ctx.tasks()) == ["א", "ב"]


def test_tasks_include_archived_and_filtered_hides_them(qtbot, ctx):
    keep, old = add_task(ctx, "פעילה"), add_task(ctx, "ישנה")
    ctx.repo.set_task_archived(old, True)
    assert sorted(t.title for t in ctx.tasks()) == ["ישנה", "פעילה"]
    assert [t.title for t in ctx.filtered()] == ["פעילה"]
    assert sorted(t.title for t in ctx.filtered(include_archived=True)) == ["ישנה", "פעילה"]
    assert keep != old


def test_rows_have_derived_fields_for_the_overridden_today(qtbot, ctx):
    ctx.set_today(TODAY)
    add_task(ctx, "קרובה", current_due=(TODAY + timedelta(days=2)).isoformat())
    add_task(ctx, "רחוקה", current_due=(TODAY + timedelta(days=30)).isoformat())
    add_task(ctx, "באיחור", current_due=(TODAY - timedelta(days=1)).isoformat())
    add_task(ctx, "ללא מועד")
    by_title = {t.title: t for t in ctx.tasks()}
    assert by_title["קרובה"].deadline == logic.DEADLINE_SOON and by_title["קרובה"].days_left == 2
    assert by_title["רחוקה"].deadline == logic.DEADLINE_OK
    assert by_title["באיחור"].deadline == logic.DEADLINE_OVERDUE
    assert by_title["ללא מועד"].deadline == logic.DEADLINE_NONE


def test_warning_days_setting_is_used_for_the_rows(qtbot, ctx):
    ctx.set_today(TODAY)
    add_task(ctx, "בעוד שבוע", current_due=(TODAY + timedelta(days=7)).isoformat())
    assert ctx.tasks()[0].deadline == logic.DEADLINE_OK
    ctx.repo.set_warn_days(10)
    assert ctx.tasks()[0].deadline == logic.DEADLINE_SOON


def test_set_today_recomputes_and_signals(qtbot, ctx, signals):
    add_task(ctx, "משימה", current_due="2026-12-12")
    qtbot.waitUntil(lambda: len(signals) == 1)
    ctx.set_today(date(2026, 12, 10))
    assert ctx.today() == date(2026, 12, 10) and ctx.tasks()[0].deadline == logic.DEADLINE_SOON
    ctx.set_today(date(2026, 12, 20))
    assert ctx.tasks()[0].deadline == logic.DEADLINE_OVERDUE and len(signals) == 3
    ctx.set_today(None)
    assert ctx.today() == date.today()


# ------------------------------------------------------------------------------------------ filters


def test_filtered_uses_the_shared_filters(qtbot, ctx):
    open_id, done_id = status_id(ctx, "in_progress"), status_id(ctx, "done")
    add_task(ctx, "ניסוי א", status_id=open_id)
    add_task(ctx, "ניסוי ב", status_id=done_id)
    ctx.filters.set(status_id=done_id)
    assert [t.title for t in ctx.filtered()] == ["ניסוי ב"]
    ctx.filters.reset()
    assert len(ctx.filtered()) == 2


def test_hebrew_search_ignores_niqqud_and_final_letters(qtbot, ctx):
    add_task(ctx, "שָׁלוֹם עולם")
    add_task(ctx, "מחקר ארוך טווח")
    add_task(ctx, "דוח אחר")
    ctx.filters.set(text="שלום")
    assert [t.title for t in ctx.filtered()] == ["שָׁלוֹם עולם"]
    ctx.filters.set(text="ארוכ טווח")  # a regular kaf matches the final one
    assert [t.title for t in ctx.filtered()] == ["מחקר ארוך טווח"]
    ctx.filters.set(text="מחקר   ארוך")  # extra spaces
    assert len(ctx.filtered()) == 1
    ctx.filters.set(text="אין כזה")
    assert ctx.filtered() == []


def test_filters_are_per_context(qtbot, ws, demo_ctx):
    other = AppContext(ws)
    demo_ctx.filters.set(text="x")
    assert other.filters.value.active_count() == 0


# ------------------------------------------------------------------------------------------ refresh


def test_writes_in_one_turn_give_one_data_changed(qtbot, ctx, signals):
    for n in range(5):
        add_task(ctx, f"משימה {n}")
    assert signals == []  # coalesced: nothing until the event loop runs
    qtbot.waitUntil(lambda: len(signals) == 1)
    qtbot.wait(50)
    assert len(signals) == 1
    add_task(ctx, "עוד אחת")
    qtbot.waitUntil(lambda: len(signals) == 2)


def test_a_transaction_gives_one_data_changed(qtbot, ctx, signals):
    with ctx.repo.transaction():
        for n in range(3):
            add_task(ctx, f"משימה {n}")
    qtbot.waitUntil(lambda: len(signals) == 1)
    qtbot.wait(50)
    assert len(signals) == 1 and len(ctx.tasks()) == 3


def test_reads_do_not_signal(qtbot, ctx, signals):
    ctx.tasks()
    ctx.repo.list_items("status")
    qtbot.wait(50)
    assert signals == []


def test_failed_write_does_not_signal_or_mark_stale(qtbot, ctx, signals):
    from manager_ist.repo import UserError

    ctx.workspace.prefs["workbook"]["stale"] = False
    with pytest.raises(UserError):
        ctx.repo.save_task({"title": "   "}, [], [])
    qtbot.wait(50)
    assert signals == [] and ctx.workspace.prefs["workbook"]["stale"] is False


def test_refresh_drops_the_cache_and_signals_now(qtbot, ctx, signals):
    first = ctx.tasks()
    ctx.refresh()
    assert len(signals) == 1 and ctx.tasks() is not first


def test_refresh_cancels_a_pending_coalesced_refresh(qtbot, ctx, signals):
    add_task(ctx)
    ctx.refresh()
    qtbot.wait(80)
    assert len(signals) == 1


def test_a_write_marks_the_workbook_stale_and_remembers_it_on_disk(qtbot, ctx):
    ctx.workspace.prefs["workbook"]["stale"] = False  # as right after a refresh of the workbook
    ctx.workspace.save_prefs()
    add_task(ctx)
    assert ctx.workspace.prefs["workbook"]["stale"] is True  # at once, not after the coalescing delay
    saved = json.loads((ctx.workspace.folder / "workspace.json").read_text(encoding="utf-8"))
    assert saved["workbook"]["stale"] is True


def test_an_update_of_a_task_does_not_mark_the_workbook_stale_or_refresh_the_pages(qtbot, ctx, signals):
    task_id = add_task(ctx)
    qtbot.waitUntil(lambda: bool(signals), timeout=2000)
    signals.clear()
    ctx.workspace.prefs["workbook"]["stale"] = False  # as right after a refresh of the workbook
    ctx.repo.add_update(task_id, "הנתונים הגיעו", "2026-12-14")
    qtbot.wait(80)
    assert ctx.workspace.prefs["workbook"]["stale"] is False  # the workbook holds no updates
    assert signals == []  # and no page shows one


def test_a_workbook_flag_that_cannot_be_saved_does_not_fail_the_committed_write(qtbot, ctx, signals, monkeypatch):
    from manager_ist.repo import UserError

    def refuse() -> None:
        raise UserError("לא ניתן לשמור את העדפות סביבת העבודה")

    ctx.workspace.prefs["workbook"]["stale"] = False
    monkeypatch.setattr(ctx.workspace, "save_prefs", refuse)  # workspace.json locked by an antivirus or a sync tool
    task_id = add_task(ctx)  # must not raise
    qtbot.waitUntil(lambda: bool(signals), timeout=2000)
    assert ctx.repo.get_task(task_id)["title"] == "משימה" and ctx.workspace.prefs["workbook"]["stale"] is True


def test_rows_are_rebuilt_when_the_day_changes_without_the_midnight_timer(ctx, monkeypatch):
    """A laptop that sleeps through midnight never gets the timer event: old deadline states must not be served."""
    from manager_ist.ui import context as context_module

    class FakeDate(date):
        current = TODAY

        @classmethod
        def today(cls):
            return cls.current

    monkeypatch.setattr(context_module, "date", FakeDate)
    add_task(ctx, current_due="2026-12-11")
    assert ctx.tasks()[0].deadline == logic.DEADLINE_SOON
    FakeDate.current = TODAY + timedelta(days=3)
    assert ctx.tasks()[0].deadline == logic.DEADLINE_OVERDUE


def test_detaching_from_the_repo_stops_the_signals(qtbot, ctx, signals):
    ctx.repo.on_change = None  # what the main window does when it closes the workspace
    add_task(ctx)
    qtbot.wait(50)
    assert signals == []


def test_midnight_refreshes_and_rearms(qtbot, ctx, signals):
    assert ctx._midnight.isActive() and 0 < ctx._midnight.remainingTime() <= 86_401_000
    ctx._new_day()
    assert len(signals) == 1 and ctx._midnight.isActive()


# ------------------------------------------------------------------------------------------ edit_task


@pytest.fixture
def fake_task_dialog(monkeypatch):
    """A TaskDialog stand-in (the real one belongs to another module)."""
    made = []

    class FakeTaskDialog:
        result = QDialog.DialogCode.Accepted
        deleted: list = []  # a new class (so a new list) for every test

        def __init__(self, ctx, task_id=None, parent=None):
            made.append((ctx, task_id, parent))

        def exec(self):
            return type(self).result

        def deleteLater(self):
            type(self).deleted.append(self)

    module = types.ModuleType("manager_ist.ui.task_dialog")
    module.TaskDialog = FakeTaskDialog
    monkeypatch.setitem(sys.modules, "manager_ist.ui.task_dialog", module)
    return FakeTaskDialog, made


def test_edit_task_is_true_when_the_dialog_saved(ctx, fake_task_dialog):
    dialog, made = fake_task_dialog
    assert ctx.edit_task() is True
    assert ctx.edit_task(7, None) is True
    assert made == [(ctx, None, None), (ctx, 7, None)]
    assert len(dialog.deleted) == 2  # each closed dialog is deleted


def test_edit_task_is_false_when_the_dialog_was_cancelled(qtbot, ctx, fake_task_dialog):
    dialog, made = fake_task_dialog
    dialog.result = QDialog.DialogCode.Rejected
    parent = QDialog()
    qtbot.addWidget(parent)
    assert ctx.edit_task(3, parent) is False
    assert made == [(ctx, 3, parent)]
    assert len(dialog.deleted) == 1


def test_a_dialog_that_fails_while_open_is_deleted_too(ctx, fake_task_dialog, monkeypatch):
    dialog, _made = fake_task_dialog

    def fail(self):
        raise RuntimeError("the dialog broke")

    monkeypatch.setattr(dialog, "exec", fail)
    with pytest.raises(RuntimeError, match="broke"):
        ctx.edit_task()
    assert len(dialog.deleted) == 1


def test_a_closed_task_dialog_does_not_stay_behind_as_a_hidden_child_of_its_page(ctx, qtbot, modal):
    """Every open used to leave its 346 widgets (and several MB) behind for as long as the page lived."""
    parent = QWidget()
    qtbot.addWidget(parent)

    def open_and_cancel() -> None:
        modal(lambda dialog: dialog.reject())
        assert ctx.edit_task(None, parent) is False
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)  # what the event loop does next

    open_and_cancel()  # the first one also makes what is made only once
    before = len(QApplication.allWidgets())
    for _ in range(10):
        open_and_cancel()
    assert len(QApplication.allWidgets()) <= before + 3
    assert parent.findChildren(QDialog) == []
