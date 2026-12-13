"""The windows of the organisation (org.py): the login and the recovery of a forgotten code, the gate in the launcher and
in the main window, the header with the user, what a user is shown by the context and the Excel dialogs, and the
settings section "מבנה ארגוני ומשתמשים". Fictional people only; message boxes by the `dialogs` fixture."""

from __future__ import annotations

import sqlite3
from datetime import date

import pytest
from openpyxl import load_workbook
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QDialog, QPushButton

from manager_ist import org, workspace
from manager_ist.ui import excel_ui, login_dialog, widgets
from manager_ist.ui.dashboard import DashboardPage
from manager_ist.ui.launcher import LauncherWindow
from manager_ist.ui.login_dialog import KeyDialog, LoginDialog, RecoveryDialog
from manager_ist.ui.main_window import STALE_TEXT, MainWindow
from manager_ist.ui.settings_org import (
    EDITOR_STATUS,
    NOT_REMOVE_YOURSELF,
    NOT_YOUR_PLACE,
    NOTE,
    READ_ONLY_STATUS,
    SETUP_STATUS,
    OrgSection,
)
from manager_ist.ui.settings_page import SECTIONS, SettingsPage
from manager_ist.ui.tasks_page import TasksPage
from manager_ist.ui.widgets import MENU_MARK, LtrLabel

HEAD_CODE, S1_CODE, S2_CODE, NEW_CODE = "ראש-1234", "מדור-1111", "חבר-2222", "חדש-9999"


@pytest.fixture(autouse=True)
def fresh_lockout():
    """The lockout of the program is module state: no test starts waiting for the wrong codes of another."""
    org.LOGIN_LOCKOUT.succeeded()
    yield
    org.LOGIN_LOCKOUT.succeeded()


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class Company:
    """ענף א (דנה כהן) -> מדור 1 (יואב לוי), מדור 2 (טל אבני: a member); every one of them has a code. Three tasks."""

    def __init__(self, workspace_):
        self.ws = workspace_
        self.repo = repo = workspace_.repo
        self.head, self.key = org.first_setup(repo, "דנה כהן", "ענף א", HEAD_CODE)
        self.branch = org.list_units(repo)[0].id
        self.s1 = org.add_unit(repo, "מדור 1", self.branch)
        self.s2 = org.add_unit(repo, "מדור 2", self.branch)
        self.s1_head = self.user("יואב לוי", self.s1, "section_head", S1_CODE)
        self.s2_member = self.user("טל אבני", self.s2, "member", S2_CODE)
        self.task("של מדור 1", responsible_id=self.s1_head)
        self.task("של מדור 2", responsible_id=self.s2_member)
        self.task("של הראש", responsible_id=self.head)

    def user(self, name: str, unit: int, role: str, code: str | None = None) -> int:
        person = self.repo.add_person(name)
        org.assign(self.repo, person, unit, role)
        if code:
            org.set_code(self.repo, person, code)
        return person

    def task(self, title: str, **fields) -> int:
        return self.repo.save_task({"title": title, **fields}, [], [])


@pytest.fixture
def company(ws):
    return Company(ws)


def press(root, text: str) -> None:
    """Clicks the push button with this text."""
    next(b for b in root.findChildren(QPushButton) if b.text() == text).click()


def type_code(dialog: LoginDialog, code: str) -> None:
    dialog.field.setText(code)
    dialog.enter_button.click()


def acknowledge(dialog) -> None:
    """Answers the window of the recovery key (it can be closed only with its button)."""
    try:
        assert isinstance(dialog, KeyDialog)
    finally:
        dialog.saved_button.click()


def titles(rows) -> set[str]:
    return {row.title for row in rows}


# ------------------------------------------------------------------------------------------ the login window


def test_the_login_asks_for_the_code_with_dots_and_a_wrong_code_enters_nobody(company, qtbot):
    dialog = LoginDialog(company.repo, None, org.Lockout(Clock()))
    qtbot.addWidget(dialog)
    assert dialog.windowTitle() == "קוד כניסה" and dialog.field.echoMode() == dialog.field.EchoMode.Password
    assert dialog.problem.isHidden() and dialog.forgot_button.text() == "שכחתי את הקוד"
    type_code(dialog, "לא-נכון")
    assert dialog.user is None and dialog.result() != QDialog.DialogCode.Accepted
    assert dialog.problem.text() == "הקוד שגוי" and not dialog.problem.isHidden()
    assert dialog.field.hasSelectedText() or dialog.field.text() == ""  # the wrong text is ready to be replaced


class CountedLockout(org.Lockout):
    def __init__(self):
        super().__init__(Clock())
        self.misses = 0

    def failed(self) -> None:
        self.misses += 1
        super().failed()


def test_the_enter_key_after_a_wrong_code_counts_one_try_and_never_opens_the_recovery(company, qtbot, monkeypatch):
    opened = []
    monkeypatch.setattr(RecoveryDialog, "exec", lambda self: opened.append(self) or 0)
    lockout = CountedLockout()
    dialog = LoginDialog(company.repo, None, lockout)
    qtbot.addWidget(dialog)
    dialog.show()
    qtbot.waitExposed(dialog)
    dialog.field.setText("לא-נכון")
    qtbot.keyClick(dialog.field, Qt.Key.Key_Return)  # a real key: it reaches the default button of the window
    assert (lockout.misses, opened) == (1, []) and dialog.problem.text() == "הקוד שגוי"
    assert not dialog.forgot_button.isDefault() and not dialog.forgot_button.autoDefault()
    qtbot.keyClick(dialog.field, Qt.Key.Key_Return)  # an empty field
    assert (lockout.misses, opened) == (2, [])


def test_the_right_code_enters_the_user_whose_code_it_is_and_enter_in_the_field_does_the_same(company, qtbot):
    dialog = LoginDialog(company.repo, None, org.Lockout(Clock()))
    qtbot.addWidget(dialog)
    dialog.show()
    qtbot.waitExposed(dialog)
    dialog.field.setText(f"  {S1_CODE}  ")  # spaces at the ends do not count
    qtbot.keyClick(dialog.field, Qt.Key.Key_Return)
    assert dialog.result() == QDialog.DialogCode.Accepted
    assert dialog.user.id == company.s1_head and dialog.user.role == "section_head"


def test_five_wrong_codes_stop_the_login_for_thirty_seconds_even_for_the_right_code(company, qtbot):
    clock = Clock()
    dialog = LoginDialog(company.repo, None, org.Lockout(clock))
    qtbot.addWidget(dialog)
    for _ in range(4):
        type_code(dialog, "לא-נכון")
    assert dialog.field.isEnabled() and "30" not in dialog.problem.text()
    type_code(dialog, "לא-נכון")  # the fifth
    assert not dialog.field.isEnabled() and not dialog.enter_button.isEnabled()
    assert "30 שניות" in dialog.problem.text() and dialog._tick.isActive()
    type_code(dialog, S1_CODE)  # the right code during the wait is not tried
    assert dialog.user is None and dialog.result() != QDialog.DialogCode.Accepted
    clock.now += 31
    dialog._tick.timeout.emit()  # a second of the real timer, after the wait is over
    assert dialog.field.isEnabled() and dialog.enter_button.isEnabled() and dialog.problem.isHidden()
    assert not dialog._tick.isActive()
    type_code(dialog, S1_CODE)
    assert dialog.user.id == company.s1_head


def test_the_wait_goes_on_in_the_next_login_window_and_a_right_code_forgives_the_wrong_ones_before_it(company, qtbot):
    lockout = org.Lockout(Clock())
    first = LoginDialog(company.repo, None, lockout)
    qtbot.addWidget(first)
    for _ in range(5):
        type_code(first, "לא-נכון")
    second = LoginDialog(company.repo, None, lockout)  # closing the window does not end the wait
    qtbot.addWidget(second)
    assert not second.field.isEnabled() and "30 שניות" in second.problem.text()
    forgiving = org.Lockout(Clock())
    for _ in range(4):
        forgiving.failed()
    third = LoginDialog(company.repo, None, forgiving)
    qtbot.addWidget(third)
    type_code(third, HEAD_CODE)
    for _ in range(4):
        forgiving.failed()
    assert forgiving.wait_left() == 0  # the count started again from zero after the right code


def test_the_login_gate_of_the_program_uses_one_lockout_for_every_workspace(company, qtbot):
    dialog = LoginDialog(company.repo)
    qtbot.addWidget(dialog)
    assert dialog.lockout is org.LOGIN_LOCKOUT


# ------------------------------------------------------------------------------------------ the forgotten code


def forgot_flow(dialog: LoginDialog, modal, fill) -> None:
    """Opens "שכחתי את הקוד" from the login window and lets `fill(recovery_dialog)` do the work in it."""
    modal(fill)
    dialog.forgot_button.click()


def test_the_recovery_key_sets_a_new_code_for_a_branch_head_and_the_old_one_stops_working(
    company, qtbot, modal, dialogs
):
    dialog = LoginDialog(company.repo, None, org.Lockout(Clock()))
    qtbot.addWidget(dialog)

    def fill(recovery: RecoveryDialog) -> None:
        assert [recovery.head.itemText(i) for i in range(recovery.head.count())] == ["דנה כהן"]  # only branch heads
        recovery.key.setText(company.key.lower().replace("-", " "))  # the case, dashes and spaces do not matter
        recovery.new.setText(NEW_CODE)
        recovery.again.setText(NEW_CODE)
        recovery.save_button.click()

    dialogs.expect("say")
    forgot_flow(dialog, modal, fill)
    assert "הקוד החדש נשמר" in dialogs.texts("say")[0] and dialog.field.text() == ""
    assert org.find_user_by_code(company.repo, HEAD_CODE) is None
    assert org.find_user_by_code(company.repo, NEW_CODE).id == company.head
    assert org.find_user_by_code(company.repo, S1_CODE).id == company.s1_head  # the others keep theirs
    type_code(dialog, NEW_CODE)
    assert dialog.user.id == company.head


@pytest.mark.parametrize(
    ("key", "new", "again", "message"),
    [
        ("XXXX-XXXX-XXXX-XXXX", NEW_CODE, NEW_CODE, "מפתח השחזור שגוי"),
        (None, NEW_CODE, "אחר-0000", "שני הקודים החדשים אינם זהים"),
        (None, "123", "123", "לפחות"),
        (None, S1_CODE, S1_CODE, "כבר בשימוש"),
    ],
)
def test_a_refused_recovery_says_why_and_changes_nothing(company, qtbot, modal, key, new, again, message):
    dialog = LoginDialog(company.repo, None, org.Lockout(Clock()))
    qtbot.addWidget(dialog)
    seen = []

    def fill(recovery: RecoveryDialog) -> None:
        recovery.key.setText(key or company.key)
        recovery.new.setText(new)
        recovery.again.setText(again)
        recovery.save_button.click()
        seen.append(recovery.problem.text())
        assert recovery.result() != QDialog.DialogCode.Accepted
        recovery.reject()

    forgot_flow(dialog, modal, fill)
    assert message in seen[0]
    if message == "כבר בשימוש":
        assert "יואב" not in seen[0]  # it does not say whose the code is
    assert org.find_user_by_code(company.repo, HEAD_CODE).id == company.head


def test_a_wrong_recovery_key_counts_like_a_wrong_code_and_the_wait_stops_the_key_too(company, qtbot, modal):
    lockout = org.Lockout(Clock())
    dialog = LoginDialog(company.repo, None, lockout)
    qtbot.addWidget(dialog)
    seen = []

    def fill(recovery: RecoveryDialog) -> None:
        recovery.key.setText("XXXX-XXXX-XXXX-XXXX")
        recovery.new.setText(NEW_CODE)
        recovery.again.setText(NEW_CODE)
        for _ in range(5):
            recovery.save_button.click()
        seen.append((recovery.problem.text(), recovery.save_button.isEnabled()))
        recovery.key.setText(company.key)  # even the right key is not tried during the wait
        recovery.save_button.click()
        recovery.reject()

    forgot_flow(dialog, modal, fill)
    assert "30 שניות" in seen[0][0] and seen[0][1] is False
    assert lockout.wait_left() == 30
    assert not dialog.field.isEnabled()  # the login window under it waits as well
    assert org.find_user_by_code(company.repo, HEAD_CODE).id == company.head


def test_a_workspace_without_a_branch_head_has_nobody_to_recover(ws, qtbot):
    dialog = RecoveryDialog(ws.repo, None, org.Lockout(Clock()))
    qtbot.addWidget(dialog)
    assert dialog.head.count() == 0
    dialog.key.setText("XXXX-XXXX-XXXX-XXXX")
    dialog.save_button.click()
    assert dialog.problem.text() == "מפתח השחזור שגוי"  # no key exists: nothing matches


# ------------------------------------------------------------------------------------------ the recovery key window


def test_the_recovery_key_is_shown_once_and_the_window_closes_only_with_its_button(qtbot):
    dialog = KeyDialog("ABCD-EFGH-JKLM-NPQR")
    qtbot.addWidget(dialog)
    dialog.show()
    shown = next(label for label in dialog.findChildren(LtrLabel) if "ABCD" in label.text())
    assert shown.text() == "ABCD-EFGH-JKLM-NPQR"
    assert dialog.saved_button.text() == "שמרתי את המפתח" and dialog.saved_button.isDefault()
    dialog.reject()  # Escape and the close button
    dialog.close()
    assert dialog.isVisible() and dialog.result() != QDialog.DialogCode.Accepted
    dialog.saved_button.click()
    assert dialog.result() == QDialog.DialogCode.Accepted


def test_show_recovery_key_waits_for_the_button(qtbot, modal):
    seen = []
    modal(lambda dialog: (seen.append(dialog.windowTitle()), acknowledge(dialog)))
    login_dialog.show_recovery_key(None, "ABCD-EFGH-JKLM-NPQR")
    assert seen == ["מפתח שחזור"]


# ------------------------------------------------------------------------------------------ the gate


def test_a_workspace_without_codes_opens_with_no_login_window_at_all(ws, monkeypatch):
    monkeypatch.setattr(LoginDialog, "exec", lambda self: pytest.fail("a login window for a workspace with no codes"))
    ws.user_id = 7  # whatever was there: nobody is logged in to a workspace without codes
    assert login_dialog.log_in(ws, None) is True and ws.user_id is None
    person = ws.repo.add_person("דנה כהן")  # people, units and roles alone do not make a login either
    org.assign(ws.repo, person, org.add_unit(ws.repo, "ענף"), "branch_head")
    assert not org.login_required(ws.repo)
    assert login_dialog.log_in(ws, None) is True and ws.user_id is None


def test_with_codes_the_gate_asks_and_remembers_who_entered(company, modal):
    modal(lambda dialog: type_code(dialog, S2_CODE))
    assert login_dialog.log_in(company.ws, None, org.Lockout(Clock())) is True
    assert company.ws.user_id == company.s2_member


def test_giving_up_the_login_enters_nobody(company, modal):
    modal(lambda dialog: dialog.reject())
    assert login_dialog.log_in(company.ws, None, org.Lockout(Clock())) is False
    assert company.ws.user_id is None


@pytest.fixture
def launcher(qtbot):
    window = LauncherWindow()
    qtbot.addWidget(window)
    window.show()
    return window


def organised_workspace(tmp_path, with_codes: bool):
    """A closed-and-opened-again workspace of the launcher, with the company of the tests (or without codes)."""
    created = workspace.create_workspace(str(tmp_path), "ארגון")
    if with_codes:
        company = Company(created)
        return created, company
    return created, None


def test_the_launcher_asks_for_the_code_before_it_hands_the_workspace_over(launcher, tmp_path, modal):
    opened, company = organised_workspace(tmp_path, with_codes=True)
    handed = []
    launcher.workspace_opened.connect(handed.append)
    modal(lambda dialog: type_code(dialog, HEAD_CODE))
    launcher._opened(opened)
    try:
        assert handed == [opened] and opened.user_id == company.head
    finally:
        opened.close()


def test_giving_up_at_the_login_closes_the_workspace_and_stays_at_the_launcher(launcher, tmp_path, modal):
    opened, _company = organised_workspace(tmp_path, with_codes=True)
    handed = []
    launcher.workspace_opened.connect(handed.append)
    modal(lambda dialog: dialog.reject())
    launcher._opened(opened)
    assert handed == [] and launcher.isVisible()
    with pytest.raises(sqlite3.ProgrammingError):
        opened.conn.execute("SELECT 1")  # the workspace was closed
    assert workspace.load_recents()[0]["path"] == str(opened.folder)  # it stays in the list of recent ones


def test_a_workspace_without_codes_is_handed_over_as_before_without_any_window(launcher, tmp_path, monkeypatch):
    monkeypatch.setattr(LoginDialog, "exec", lambda self: pytest.fail("a login window for a workspace with no codes"))
    opened, _ = organised_workspace(tmp_path, with_codes=False)
    handed = []
    launcher.workspace_opened.connect(handed.append)
    launcher._opened(opened)
    try:
        assert handed == [opened] and opened.user_id is None
    finally:
        opened.close()


# ------------------------------------------------------------------------------------------ the main window


@pytest.fixture
def window(ctx, qtbot):
    win = MainWindow(ctx)
    win.resize(1366, 768)
    win.show()
    qtbot.waitExposed(win)
    yield win
    win.hide()
    win.deleteLater()


def test_without_a_login_the_header_has_no_user_and_nothing_else_changes(window, ctx):
    assert ctx.user is None and ctx.me_person_id() is None and ctx.sees_everything()
    assert window.user_button.isHidden()
    assert window.name_label.text() == ctx.repo.workspace_name()


def test_the_header_shows_role_unit_and_name_at_its_right_edge_and_a_menu_to_change_user(window, ctx, company):
    ctx.log_in(company.s1_head)
    assert window.user_button.isVisible()
    assert window.user_button.text() == f"ראש מדור · מדור 1\nיואב לוי {MENU_MARK}"
    assert [a.text() for a in window.user_button.menu().actions()] == ["החלפת משתמש"]  # a tool button's menu blocks if shown
    header = window.user_button.parentWidget()
    assert window.user_button.mapTo(header, window.user_button.rect().topRight()).x() > header.width() // 2  # RTL: right


def test_the_rank_of_a_task_giver_is_part_of_the_header_text(window, ctx, company):
    company.repo.conn.execute("UPDATE person SET issuer_rank = 2 WHERE id = ?", (company.head,))
    company.repo.conn.commit()
    ctx.log_in(company.head)
    assert window.user_button.text() == f"ראש ענף · ענף א\nדנה כהן · דרגה 2 {MENU_MARK}"


def test_the_header_follows_the_user_who_logs_in_and_hides_when_the_login_is_over(window, ctx, company):
    ctx.log_in(company.s2_member)
    assert "חבר צוות · מדור 2" in window.user_button.text()
    ctx.log_in(company.head)
    assert "ראש ענף · ענף א" in window.user_button.text()
    ctx.log_in(None)
    assert window.user_button.isHidden()


def test_at_the_minimum_size_the_user_and_the_buttons_of_the_header_all_fit_without_overlap(window, ctx, company):
    ctx.workspace.prefs["workbook"]["refreshed_at"] = "2026-12-10T10:00:00"
    ctx.log_in(company.head)
    window.resize(1100, 680)
    QApplication.processEvents()
    buttons = [window.user_button, window.stale_button, window.add_button, window.import_button, window.export_button]
    assert window.stale_button.isVisible() and window.user_button.isVisible()
    for button in buttons:
        assert button.width() >= button.sizeHint().width(), button.text()
        assert window.rect().contains(button.mapTo(window, button.rect().topLeft())), button.text()
        assert window.rect().contains(button.mapTo(window, button.rect().bottomRight())), button.text()
    spans = sorted((b.mapTo(window, b.rect().topLeft()).x(), b.mapTo(window, b.rect().topRight()).x()) for b in buttons)
    assert all(before[1] < after[0] for before, after in zip(spans, spans[1:], strict=False))


@pytest.mark.parametrize(
    ("long_unit", "long_name"),
    [
        ("מערך הפיתוח והניסויים של הענף " * 2, "שם פרטי ארוך מאוד ושם משפחה ארוך עוד יותר"),
        ("W" * 40, "M" * 40),  # the widest letters
        ("מ" * 60, "ש" * 60),
    ],
)
def test_a_very_long_unit_and_person_name_is_cut_in_the_chip_and_the_chip_stays_clear_of_the_sidebar(
    window, ctx, company, long_unit, long_name
):
    org.rename_unit(company.repo, company.s1, long_unit.strip())
    company.repo.update_person(company.s1_head, long_name)
    ctx.log_in(company.s1_head)
    window.resize(1100, 680)
    QApplication.processEvents()
    chip = window.user_button
    assert "…" in chip.text() and long_unit.strip() not in chip.text() and long_name not in chip.text()
    assert long_unit.strip() in chip.toolTip() and long_name in chip.toolTip()  # whole in the tooltip
    header = chip.parentWidget()
    assert header.rect().contains(chip.mapTo(header, chip.rect().topLeft()))  # inside the header, not under the sidebar
    assert header.rect().contains(chip.mapTo(header, chip.rect().bottomRight()))


def test_changing_user_hides_the_pages_while_the_code_is_asked_and_shows_what_the_new_user_may_see(
    window, ctx, company, modal
):
    ctx.log_in(company.head)
    window.show_page(1)
    ctx.settings_unlocked = True
    seen = []

    def other_user(dialog) -> None:
        seen.append(window.centralWidget().isVisible())  # nothing of the one who leaves stays in view
        type_code(dialog, S2_CODE)

    modal(other_user)
    window.switch_user()
    assert seen == [False] and window.centralWidget().isVisible()
    assert ctx.me_person_id() == company.s2_member and ctx.settings_unlocked is False
    assert window.stack.currentIndex() == 0 and "חבר צוות · מדור 2" in window.user_button.text()
    assert titles(ctx.tasks()) == {"של מדור 2"}


def test_changing_user_also_closes_the_window_of_today_so_nothing_of_the_one_who_leaves_stays_in_view(
    window, ctx, company, modal
):
    from shiboken6 import isValid

    from manager_ist.ui.today_dialog import TodayDialog

    ctx.log_in(company.head)
    today_window = TodayDialog(ctx, window)
    today_window.show()
    assert today_window.isVisible()
    seen = []

    def other_user(dialog) -> None:
        seen.append(isValid(today_window) and today_window.isVisible())
        type_code(dialog, S2_CODE)

    modal(other_user)
    window.switch_user()
    assert seen == [False]


def test_saving_the_order_of_a_personal_report_keeps_the_places_of_tasks_the_user_does_not_see(
    ctx, company, qtbot, monkeypatch
):
    from manager_ist.ui.person_report import PersonReportDialog

    hidden = company.task("נסתרת", responsible_id=company.s2_member)  # of the other section
    first = company.repo.save_task({"title": "משותפת א", "responsible_id": company.s1_head}, [company.s2_member], [])
    second = company.repo.save_task({"title": "משותפת ב", "responsible_id": company.s1_head}, [company.s2_member], [])
    company.repo.set_person_task_order(company.s2_member, [hidden, second, first])  # saved by someone who sees all
    ctx.refresh()
    ctx.log_in(company.s1_head)
    report = PersonReportDialog(ctx)
    qtbot.addWidget(report)
    report.person_combo.setCurrentIndex(report.person_combo.findData(company.s2_member))
    assert [row.id for row in report.rows] == [second, first]  # he sees two of the three
    report._move(1, 0)
    assert report._save()
    assert company.repo.person_task_order(company.s2_member) == [first, second, hidden]
    ctx.log_in(company.s2_member)  # a person none of whose tasks the user sees is told so plainly
    company.repo.save_task({"title": "של אחר", "responsible_id": company.head}, [], [])
    other = PersonReportDialog(ctx)
    qtbot.addWidget(other)
    other.person_combo.setCurrentIndex(other.person_combo.findData(company.head))
    assert other.status.text() == "אין משימות פתוחות לאדם הזה בתצוגה שלך."


def test_giving_up_when_changing_user_closes_the_workspace(window, ctx, company, modal, qtbot):
    ctx.log_in(company.head)
    modal(lambda dialog: dialog.reject())
    with qtbot.waitSignal(window.workspace_closed, timeout=3000):
        window.switch_user()
    assert not window.isVisible()


def test_the_wait_of_the_login_also_stops_a_change_of_user(window, ctx, company, modal):
    ctx.log_in(company.head)
    for _ in range(5):
        org.LOGIN_LOCKOUT.failed()
    seen = []

    def blocked(dialog) -> None:
        seen.append((dialog.field.isEnabled(), "שניות" in dialog.problem.text()))
        dialog.reject()

    modal(blocked)
    window.switch_user()
    assert seen == [(False, True)]


# ------------------------------------------------------------------------------------------ what is shown


def test_the_context_shows_a_logged_in_user_only_his_tasks_and_everybody_all_of_them_without_a_login(ctx, company):
    assert titles(ctx.tasks()) == {"של מדור 1", "של מדור 2", "של הראש"}
    ctx.log_in(company.s1_head)
    assert titles(ctx.tasks()) == {"של מדור 1"} and ctx.me_person_id() == company.s1_head
    ctx.log_in(company.head)
    assert titles(ctx.tasks()) == {"של מדור 1", "של מדור 2", "של הראש"}
    ctx.log_in(None)
    assert ctx.me_person_id() is None and len(ctx.tasks()) == 3


def test_logging_in_makes_every_page_redraw(ctx, company, qtbot):
    with qtbot.waitSignal(ctx.data_changed, timeout=2000):
        ctx.log_in(company.s2_member)
    assert ctx.user.name == "טל אבני"


def test_the_filtered_list_and_the_search_work_on_what_the_user_may_see(ctx, company):
    ctx.log_in(company.s2_member)
    assert titles(ctx.filtered()) == {"של מדור 2"}
    ctx.filters.set(text="של")
    assert titles(ctx.filtered()) == {"של מדור 2"}  # the words of a task nobody shows him find nothing
    ctx.filters.set(text="מדור 1")
    assert ctx.filtered() == []


def test_a_task_the_user_enters_is_his_even_when_it_belongs_to_the_unit_of_another(ctx, company):
    ctx.log_in(company.s2_member)
    mine = company.task("שהזנתי", responsible_id=company.s1_head, enterer_id=ctx.me_person_id())
    assert mine in {row.id for row in ctx.tasks()}  # entered by him: the hook of the task form is enterer_id
    company.task("בלי מזין", responsible_id=company.s1_head)
    assert "בלי מזין" not in titles(ctx.tasks())


def test_the_form_of_a_user_starts_with_him_as_the_enterer_so_his_new_task_stays_in_his_view(ctx, company, qtbot):
    from manager_ist.ui.task_dialog import TaskDialog

    ctx.log_in(company.s2_member)
    dialog = TaskDialog(ctx)
    qtbot.addWidget(dialog)
    assert dialog.combos["enterer_id"].currentText() == "טל אבני"
    dialog.title.setText("שהזנתי בטופס")
    responsible = dialog.combos["responsible_id"]
    responsible.setCurrentIndex(responsible.findText("יואב לוי"))  # the head of the other unit
    dialog._save(True)  # "save and add another": the next task of the series keeps the enterer
    assert "שהזנתי בטופס" in titles(ctx.tasks())
    assert dialog.combos["enterer_id"].currentText() == "טל אבני"
    ctx.log_in(None)
    assert TaskDialog(ctx).combos["enterer_id"].currentText() == "ללא"  # without a login nothing is filled in


def test_a_user_who_may_see_no_task_is_not_told_the_workspace_is_empty(ctx, company, qtbot):
    empty_unit = org.add_unit(company.repo, "מדור 3", company.branch)  # a unit that has no task
    lonely = company.user("בודד שחר", empty_unit, "member", "קוד-בודד-1")
    ctx.log_in(lonely)
    assert not ctx.tasks()  # tasks exist in the workspace, none is for him
    dashboard, tasks = DashboardPage(ctx), TasksPage(ctx)
    for page in (dashboard, tasks):
        qtbot.addWidget(page)
        page.refresh()
    assert "מוצגות רק משימות היחידה שלכם" in tasks.table.empty_label.text()
    assert "מוצגות רק משימות היחידה שלכם" in dashboard.table.empty_label.text()
    assert dashboard.donut.empty_text == "אין משימות להצגה"
    ctx.log_in(None)
    tasks.refresh()
    assert "אין משימות עדיין" not in tasks.table.empty_label.text()  # (the workspace has tasks: the filter text)


def test_the_dashboard_and_the_tasks_page_show_only_what_the_user_may_see(ctx, company, qtbot):
    ctx.log_in(company.s2_member)
    dashboard, tasks = DashboardPage(ctx), TasksPage(ctx)
    for page in (dashboard, tasks):
        qtbot.addWidget(page)
        page.show()
    for page in (dashboard, tasks):
        model = page.table.model()
        assert [model.index(row, 1).data() for row in range(model.rowCount())] == ["של מדור 2"]
    ctx.log_in(company.head)
    qtbot.waitUntil(lambda: dashboard.table.model().rowCount() == 3 and tasks.table.model().rowCount() == 3, timeout=3000)


def test_the_export_holds_only_the_tasks_the_user_may_see(ctx, company, dialogs, tmp_path):
    ctx.log_in(company.s1_head)
    target = str(tmp_path / "out.xlsx")
    dialogs.expect("pick_save_file", target)
    dialogs.expect("say")
    excel_ui.export_tasks_dialog(ctx, None, filtered=False)
    sheet = load_workbook(target)["משימות"]
    assert [sheet.cell(r, 2).value for r in range(2, sheet.max_row + 1)] == ["של מדור 1"]


def test_the_workbook_of_everybody_is_not_refreshed_from_a_part_of_the_tasks(ctx, company, dialogs, monkeypatch):
    monkeypatch.setattr(widgets, "run_and_wait", lambda *a, **k: pytest.fail("the workbook was written"))
    ctx.log_in(company.s1_head)
    assert not ctx.sees_everything()
    dialogs.expect("say")
    excel_ui.refresh_workbook_dialog(ctx, None)
    assert dialogs.texts("say") == [excel_ui.WORKBOOK_FOR_ALL_TEXT]
    assert "כל המשימות" in excel_ui.WORKBOOK_FOR_ALL_TEXT


def test_the_branch_head_of_the_only_top_unit_refreshes_the_workbook_with_every_task(ctx, company, dialogs):
    ctx.log_in(company.head)
    assert ctx.sees_everything()
    dialogs.expect("say")
    excel_ui.refresh_workbook_dialog(ctx, None)
    sheet = load_workbook(ctx.workspace.workbook_path)["משימות"]
    assert sorted(sheet.cell(r, 2).value for r in range(2, sheet.max_row + 1)) == sorted(
        ["של מדור 1", "של מדור 2", "של הראש"]
    )


def test_a_second_branch_takes_the_right_to_refresh_the_workbook_from_the_first_branch_head(ctx, company):
    org.add_unit(ctx.repo, "ענף ב")
    ctx.log_in(company.head)
    assert not ctx.sees_everything()


def test_the_button_of_a_stale_workbook_is_only_for_the_one_who_may_refresh_it(window, ctx, company):
    ctx.workspace.prefs["workbook"]["refreshed_at"] = "2026-12-10T10:00:00"
    ctx.workspace.prefs["workbook"]["stale"] = True
    ctx.log_in(company.head)
    assert window.stale_button.isVisible()
    assert window.stale_button.text() == "" and window.stale_button.accessibleName() == STALE_TEXT  # room for the user
    ctx.log_in(company.s1_head)
    assert window.stale_button.isHidden()
    ctx.log_in(None)
    assert window.stale_button.isVisible() and window.stale_button.text() == STALE_TEXT


# ------------------------------------------------------------------------------------------ the settings section


@pytest.fixture
def section(ctx, qtbot):
    widget = OrgSection(ctx)
    qtbot.addWidget(widget)
    widget.show()
    return widget


def pick_unit(section: OrgSection, name: str) -> None:
    (item,) = section.tree.findItems(name, Qt.MatchFlag.MatchExactly | Qt.MatchFlag.MatchRecursive)
    section.tree.setCurrentItem(item)


def pick_person(section: OrgSection, name: str) -> None:
    row = next(i for i, person in enumerate(section._people) if person.name == name)
    section.table.setCurrentCell(row, 0)  # never selectRow: it selects nothing in a right-to-left table
    assert section._selected_person().name == name


def unit_names(section: OrgSection) -> list[str]:
    return [u.name for u, _ in org.unit_rows(org.list_units(section.ctx.repo))]


def table_rows(section: OrgSection) -> dict[str, list[str]]:
    table = section.table
    return {
        table.item(row, 0).text(): [table.item(row, column).text() for column in (1, 2, 3)]
        for row in range(table.rowCount())
    }


def test_a_new_workspace_starts_with_the_first_setup_and_says_plainly_that_this_is_not_security(section):
    assert section.stack.currentIndex() == 0 and section.status.text() == SETUP_STATUS
    assert section.note.text() == NOTE
    for sentence in ("מסנן תצוגה", "לא אבטחה", "אינו מוצפן", "הרשאות של מערכת ההפעלה על תיקיות בשרת הקבצים"):
        assert sentence in NOTE
    assert not section.setup_code.text() and section.setup_code.echoMode() == section.setup_code.EchoMode.Password


def test_the_people_of_the_workspace_are_offered_in_the_first_setup(ctx, section):
    ctx.repo.add_person("אורי דן")
    ctx.repo.add_person("דנה כהן")
    section.reload()
    assert [section.setup_person.itemText(i) for i in range(section.setup_person.count())] == ["אורי דן", "דנה כהן"]


@pytest.mark.parametrize(
    ("code", "again", "message"),
    [("אחד-1234", "שני-1234", "שני הקודים אינם זהים"), ("12", "12", "לפחות 4 תווים")],
)
def test_a_first_setup_that_is_refused_says_why_and_creates_nothing(ctx, section, code, again, message):
    section.setup_person.setCurrentText("דנה כהן")
    section.setup_unit.setText("ענף א")
    section.setup_code.setText(code)
    section.setup_again.setText(again)
    section.setup_button.click()
    assert message in section.error.text() and not section.error.isHidden()
    assert org.list_units(ctx.repo) == [] and org.list_people(ctx.repo) == [] and not org.login_required(ctx.repo)
    assert section.stack.currentIndex() == 0


def test_a_first_setup_without_a_name_for_the_branch_creates_nothing(ctx, section):
    section.setup_person.setCurrentText("דנה כהן")
    section.setup_code.setText(HEAD_CODE)
    section.setup_again.setText(HEAD_CODE)
    section.setup_button.click()
    assert "שם היחידה" in section.error.text()
    assert org.list_people(ctx.repo) == [] and org.list_units(ctx.repo) == []  # all or nothing


def test_the_first_setup_shows_the_recovery_key_once_and_logs_the_new_branch_head_in(ctx, section, modal):
    shown = []

    def key_window(dialog) -> None:
        try:
            shown.append(next(label.text() for label in dialog.findChildren(LtrLabel) if "-" in label.text()))
        finally:
            acknowledge(dialog)

    section.setup_person.setCurrentText("דנה כהן")
    section.setup_unit.setText("ענף א")
    section.setup_code.setText(HEAD_CODE)
    section.setup_again.setText(HEAD_CODE)
    modal(key_window)
    section.setup_button.click()
    (key,) = shown
    assert len(key.replace("-", "")) == 16 and org.recovery_key_ok(ctx.repo, key)
    assert section.setup_code.text() == "" and section.setup_again.text() == ""
    person = org.list_people(ctx.repo)[0]
    assert (person.name, person.unit_name, person.role) == ("דנה כהן", "ענף א", "branch_head") and person.has_code
    assert ctx.me_person_id() == person.id  # the one who has just set it up is not locked out of the program
    assert section.stack.currentIndex() == 1 and section.status.text() == EDITOR_STATUS
    assert table_rows(section) == {"דנה כהן": ["ענף א", "ראש ענף", "קיים"]}
    assert unit_names(section) == ["ענף א"]
    assert key not in repr(ctx.repo.conn.execute("SELECT key, value FROM setting").fetchall())  # only its hash


def test_a_person_of_the_workspace_becomes_the_first_branch_head(ctx, section, modal):
    dana = ctx.repo.add_person("דנה כהן")
    section.reload()
    section.setup_person.setCurrentText("דנה כהן")
    section.setup_unit.setText("ענף א")
    section.setup_code.setText(HEAD_CODE)
    section.setup_again.setText(HEAD_CODE)
    modal(acknowledge)
    section.setup_button.click()
    assert [p.id for p in org.list_people(ctx.repo)] == [dana] and ctx.me_person_id() == dana


@pytest.fixture
def editor(ctx, company, section):
    """The editor page, as the branch head of the company sees it."""
    ctx.log_in(company.head)
    section.reload()
    assert section.stack.currentIndex() == 1 and section.status.text() == EDITOR_STATUS
    return section


def test_the_tree_and_the_people_are_shown_with_unit_role_and_whether_there_is_a_code(editor, company):
    assert unit_names(editor) == ["ענף א", "מדור 1", "מדור 2"]
    top = editor.tree.topLevelItem(0)
    assert top.text(0) == "ענף א" and [top.child(i).text(0) for i in range(top.childCount())] == ["מדור 1", "מדור 2"]
    assert table_rows(editor) == {
        "דנה כהן": ["ענף א", "ראש ענף", "קיים"],
        "יואב לוי": ["מדור 1", "ראש מדור", "קיים"],
        "טל אבני": ["מדור 2", "חבר צוות", "קיים"],
    }
    person = company.repo.add_person("בלי תפקיד")
    editor.reload()
    assert table_rows(editor)["בלי תפקיד"] == ["", "", ""]
    org.assign(company.repo, person, company.s2, "member")  # a role with no code yet
    editor.reload()
    assert table_rows(editor)["בלי תפקיד"] == ["מדור 2", "חבר צוות", "אין"]


def test_a_unit_is_added_below_the_selected_one_or_as_a_new_top_unit(editor, dialogs):
    pick_unit(editor, "מדור 1")
    dialogs.expect("ask_text", "צוות 1א")
    editor.add_below_action.trigger()
    assert "תחת ענף א / מדור 1" in dialogs.calls[0][1][1]
    dialogs.expect("ask_text", "ענף ב")
    editor.add_top_action.trigger()
    assert unit_names(editor) == ["ענף א", "מדור 1", "צוות 1א", "מדור 2", "ענף ב"]
    dialogs.expect("ask_text", None)  # cancelled
    editor.add_top_action.trigger()
    assert len(unit_names(editor)) == 5 and editor.error.isHidden()


def test_a_unit_name_that_is_taken_is_refused_under_the_editor(editor, dialogs):
    pick_unit(editor, "ענף א")
    dialogs.expect("ask_text", "מדור 1")
    editor.add_below_action.trigger()
    assert "כבר יש יחידה" in editor.error.text() and not editor.error.isHidden()
    assert unit_names(editor) == ["ענף א", "מדור 1", "מדור 2"]


def test_a_unit_is_renamed_in_the_tree_and_a_refused_name_goes_back(editor):
    (item,) = editor.tree.findItems("מדור 1", Qt.MatchFlag.MatchRecursive)
    item.setText(0, "מדור א")
    QApplication.processEvents()
    assert unit_names(editor) == ["ענף א", "מדור א", "מדור 2"] and editor.error.isHidden()
    (item,) = editor.tree.findItems("מדור 2", Qt.MatchFlag.MatchRecursive)
    item.setText(0, "מדור א")  # taken by its sibling
    QApplication.processEvents()
    assert "כבר יש יחידה" in editor.error.text()
    assert unit_names(editor) == ["ענף א", "מדור א", "מדור 2"]
    shown = editor.tree.findItems("מדור", Qt.MatchFlag.MatchStartsWith | Qt.MatchFlag.MatchRecursive)
    assert {i.text(0) for i in shown} == {"מדור א", "מדור 2"}  # the tree shows the stored name again


def test_the_move_menu_offers_every_unit_but_the_selected_one_and_those_below_it(editor, company):
    org.add_unit(company.repo, "צוות 1א", company.s1)
    editor.reload()
    pick_unit(editor, "מדור 1")
    editor.move_menu.aboutToShow.emit()
    offered = [a.text() for a in editor.move_menu.actions()]
    assert offered == ["יחידה עליונה (ענף)", "ענף א", "ענף א / מדור 2"]  # not מדור 1 itself, not צוות 1א below it
    editor.move_menu.actions()[2].trigger()
    parents = {u.name: u.parent_id for u in org.list_units(company.repo)}
    assert parents["מדור 1"] == company.s2 and parents["צוות 1א"] == company.s1  # what is below it goes along
    pick_unit(editor, "מדור 1")
    editor.move_menu.aboutToShow.emit()
    editor.move_menu.actions()[0].trigger()  # to the top
    assert {u.name: u.parent_id for u in org.list_units(company.repo)}["מדור 1"] is None


def test_a_move_that_makes_two_equal_names_is_refused(editor, company):
    org.add_unit(company.repo, "מדור 1")  # a second "מדור 1", at the top
    editor.reload()
    editor.tree.setCurrentItem(editor.tree.topLevelItem(0).child(0))  # the one below ענף א; at the top it meets the other
    editor.move_menu.aboutToShow.emit()
    editor.move_menu.actions()[0].trigger()
    assert "כבר יש יחידה" in editor.error.text()


def test_removing_a_unit_asks_first_and_cancel_is_the_default(editor, company, dialogs):
    unit = org.add_unit(company.repo, "ריקה", company.s1)
    editor.reload()
    pick_unit(editor, "ריקה")
    dialogs.expect("ask", False)
    editor.delete_button.click()
    assert "ריקה" in dialogs.texts("ask")[0] and dialogs.calls[0][2] == {"yes": "הסרה", "no": "ביטול"}
    assert unit in {u.id for u in org.list_units(company.repo)}
    dialogs.expect("ask", True)
    editor.delete_button.click()
    assert unit not in {u.id for u in org.list_units(company.repo)} and unit_names(editor) == ["ענף א", "מדור 1", "מדור 2"]


def test_a_unit_with_units_or_people_is_not_removed_and_the_refusal_counts_them(editor):
    pick_unit(editor, "ענף א")
    editor.delete_button.click()  # no question was asked: `dialogs` would fail the test
    assert "2 יחידות משנה" in editor.error.text() and "אדם אחד" in editor.error.text()  # direct members only
    pick_unit(editor, "מדור 2")
    editor.delete_button.click()
    assert "אדם אחד" in editor.error.text()
    assert unit_names(editor) == ["ענף א", "מדור 1", "מדור 2"]


def test_the_shared_folder_of_a_unit_is_saved_with_the_unit_and_opened_in_the_explorer(editor, company, monkeypatch):
    opened = []
    monkeypatch.setattr(widgets, "open_folder_in_explorer", lambda parent, path: opened.append(path))
    pick_unit(editor, "מדור 1")
    assert editor.folder.text() == "" and not editor.folder.open_button.isEnabled()
    editor.folder.edit.setText(r"\\server\share\מדור 1")
    editor.folder.edit.editingFinished.emit()
    stored = {u.name: u.root_folder for u in org.list_units(company.repo)}
    assert stored == {"ענף א": "", "מדור 1": r"\\server\share\מדור 1", "מדור 2": ""}
    pick_unit(editor, "מדור 2")
    assert editor.folder.text() == ""  # another unit, another folder
    pick_unit(editor, "מדור 1")
    assert editor.folder.text() == r"\\server\share\מדור 1" and editor.folder.open_button.isEnabled()
    editor.folder.open_button.click()
    assert opened == [r"\\server\share\מדור 1"]


def test_a_place_and_a_role_are_given_in_a_window_and_it_says_when_they_do_not_fit(editor, company, modal):
    person = company.repo.add_person("רן שחר")
    editor.reload()
    pick_person(editor, "רן שחר")
    assert editor.place_button.isEnabled() and not editor.code_button.isEnabled()  # no role: no code
    seen = []

    def refuse(dialog) -> None:
        dialog.role.setCurrentIndex(dialog.role.findData("member"))  # a role with no unit
        press(dialog, "שמירה")
        seen.append(dialog.problem.text())
        dialog.unit.setCurrentIndex(dialog.unit.findData(company.s1))
        press(dialog, "שמירה")

    modal(refuse)
    editor.place_button.click()
    assert seen and "יחידה" in seen[0]
    assert table_rows(editor)["רן שחר"] == ["מדור 1", "חבר צוות", "אין"]
    assert org.get_person(company.repo, person).role == "member" and editor.code_button.isEnabled()


def test_taking_the_role_away_from_a_user_with_a_code_asks_first_because_the_code_goes(editor, company, modal, dialogs):
    pick_person(editor, "יואב לוי")
    modal(lambda dialog: (dialog.role.setCurrentIndex(0), press(dialog, "שמירה")))
    dialogs.expect("ask", False)  # "ביטול"
    editor.place_button.click()
    assert "הקוד האישי של יואב לוי יימחק" in dialogs.texts("ask")[0]
    assert org.get_person(company.repo, company.s1_head).has_code  # nothing changed
    modal(lambda dialog: (dialog.role.setCurrentIndex(0), press(dialog, "שמירה")))
    dialogs.expect("ask", True)
    editor.place_button.click()
    assert not org.get_person(company.repo, company.s1_head).has_code


def test_cancelling_the_window_of_place_and_role_changes_nothing(editor, company, modal):
    pick_person(editor, "טל אבני")
    modal(lambda dialog: (dialog.role.setCurrentIndex(0), press(dialog, "ביטול")))
    editor.place_button.click()
    assert table_rows(editor)["טל אבני"] == ["מדור 2", "חבר צוות", "קיים"]


def test_a_code_is_set_in_a_window_with_both_lines_the_same_and_not_the_code_of_another_user(editor, company, modal):
    pick_person(editor, "טל אבני")
    seen = []

    def code_window(dialog) -> None:
        for new, again in (("אחד-1234", "שני-1234"), (S1_CODE, S1_CODE), ("12", "12")):
            dialog.new.setText(new)
            dialog.again.setText(again)
            press(dialog, "שמירת הקוד")
            seen.append(dialog.problem.text())
        assert dialog.key is None and dialog.new.echoMode() == dialog.new.EchoMode.Password
        dialog.new.setText(NEW_CODE)
        dialog.again.setText(NEW_CODE)
        press(dialog, "שמירת הקוד")

    modal(code_window)
    editor.code_button.click()
    assert "אינם זהים" in seen[0] and "כבר בשימוש" in seen[1] and "יואב" not in seen[1] and "לפחות" in seen[2]
    assert org.find_user_by_code(company.repo, NEW_CODE).id == company.s2_member
    assert org.find_user_by_code(company.repo, S2_CODE) is None
    assert editor.ctx.me_person_id() == company.head  # a code of another user does not log anybody in


def test_the_first_code_of_a_workspace_with_units_and_roles_but_no_codes_shows_the_key_and_logs_him_in(ctx, section, modal):
    repo = ctx.repo
    branch = org.add_unit(repo, "ענף א")
    dana, member = repo.add_person("דנה כהן"), repo.add_person("אורי דן")
    org.assign(repo, dana, branch, "branch_head")
    org.assign(repo, member, branch, "member")
    section.reload()
    assert section.stack.currentIndex() == 1 and section.status.text() == SETUP_STATUS  # anybody edits, until a code
    assert ctx.me_person_id() is None
    pick_person(section, "אורי דן")
    seen = []

    def refused(dialog) -> None:
        dialog.new.setText(NEW_CODE)
        dialog.again.setText(NEW_CODE)
        press(dialog, "שמירת הקוד")  # the first code must be a branch head's
        seen.append(dialog.problem.text())
        press(dialog, "ביטול")

    modal(refused)
    section.code_button.click()
    assert seen and not org.login_required(repo)
    pick_person(section, "דנה כהן")
    keys = []

    def first_code(dialog) -> None:
        dialog.new.setText(HEAD_CODE)
        dialog.again.setText(HEAD_CODE)
        press(dialog, "שמירת הקוד")
        modal(lambda key_window: (keys.append(key_window.windowTitle()), acknowledge(key_window)))

    modal(first_code)
    section.code_button.click()
    assert keys == ["מפתח שחזור"] and ctx.me_person_id() == dana and section.status.text() == EDITOR_STATUS


def test_removing_a_user_asks_first_and_the_person_and_his_tasks_stay(editor, company, dialogs):
    pick_person(editor, "טל אבני")
    assert editor.remove_button.text() == "הסרת משתמש"
    dialogs.expect("ask", False)
    editor.remove_button.click()
    assert "טל אבני" in dialogs.texts("ask")[0] and "המשימות שלו יישארו" in dialogs.texts("ask")[0]
    assert table_rows(editor)["טל אבני"][1] == "חבר צוות"
    dialogs.expect("ask", True)
    editor.remove_button.click()
    assert table_rows(editor)["טל אבני"] == ["", "", ""]
    assert org.find_user_by_code(company.repo, S2_CODE) is None
    assert "של מדור 2" in {t.title for t in company.repo.all_tasks(date(2026, 12, 13))}
    assert editor.ctx.me_person_id() == company.head  # the others stay logged in


def test_a_person_with_a_unit_and_no_role_is_taken_out_of_the_unit_with_a_question(editor, company, dialogs):
    person = company.repo.add_person("רן שחר")
    org.assign(company.repo, person, company.s2, None)
    editor.reload()
    pick_person(editor, "רן שחר")
    assert editor.remove_button.text() == "הוצאה מהיחידה" and not editor.code_button.isEnabled()
    dialogs.expect("ask", True)
    editor.remove_button.click()
    assert "מדור 2" in dialogs.texts("ask")[0]
    assert table_rows(editor)["רן שחר"] == ["", "", ""]


def test_the_last_user_with_a_code_is_removed_with_a_warning_and_the_login_ends(editor, company, dialogs):
    org.remove_user(company.repo, company.s1_head)
    org.remove_user(company.repo, company.s2_member)
    editor.reload()
    pick_person(editor, "דנה כהן")
    dialogs.expect("ask", True)
    editor.remove_button.click()
    assert "המשתמש האחרון עם קוד" in dialogs.texts("ask")[0] and "בלי מסך כניסה" in dialogs.texts("ask")[0]
    assert not org.login_required(company.repo) and editor.ctx.me_person_id() is None
    assert company.repo.conn.execute("SELECT 1 FROM setting WHERE key = ?", (org.RECOVERY_SETTING,)).fetchone() is None
    assert editor.status.text() == SETUP_STATUS


def test_nobody_removes_or_moves_himself_while_others_have_codes(editor, company, dialogs):
    pick_person(editor, "דנה כהן")
    editor.place_button.click()  # no window opens: the modal helper of the next line would never be called
    assert editor.error.text() == NOT_YOUR_PLACE
    editor.remove_button.click()
    assert editor.error.text() == NOT_REMOVE_YOURSELF
    assert table_rows(editor)["דנה כהן"] == ["ענף א", "ראש ענף", "קיים"] and editor.ctx.me_person_id() == company.head


def test_a_user_who_is_not_a_branch_head_sees_the_same_tables_and_cannot_change_anything(ctx, company, section):
    ctx.log_in(company.s1_head)
    section.reload()
    assert section.stack.currentIndex() == 1 and section.status.text() == READ_ONLY_STATUS
    assert unit_names(section) == ["ענף א", "מדור 1", "מדור 2"] and len(table_rows(section)) == 3
    pick_unit(section, "מדור 1")
    pick_person(section, "טל אבני")
    for button in (
        section.add_button, section.move_button, section.delete_button, section.place_button, section.code_button,
        section.remove_button, section.folder.browse_button,
    ):  # fmt: skip
        assert not button.isEnabled(), button.text()
    assert not section.add_top_action.isEnabled() and not section.add_below_action.isEnabled()
    assert section.folder.edit.isReadOnly()
    (item,) = section.tree.findItems("מדור 1", Qt.MatchFlag.MatchRecursive)
    assert not item.flags() & Qt.ItemFlag.ItemIsEditable  # no rename by a double click
    section.table.itemDoubleClicked.emit(section.table.item(0, 0))  # and no window of place and role either
    assert section.error.isHidden() and org.get_person(ctx.repo, company.s2_member).role == "member"


def test_a_workspace_with_codes_and_nobody_logged_in_is_read_only_too(ctx, company, section):
    ctx.log_in(None)  # not reachable through the program (the login comes first), but never editable
    section.reload()
    assert section.status.text() == READ_ONLY_STATUS and not section.add_button.isEnabled()


def test_the_settings_page_follows_the_user_who_logs_in(ctx, company, qtbot):
    page = SettingsPage(ctx)
    qtbot.addWidget(page)
    page.show()
    ctx.log_in(company.head)
    QApplication.processEvents()
    assert page.org.status.text() == EDITOR_STATUS and page.org.add_button.isEnabled()
    ctx.log_in(company.s2_member)
    QApplication.processEvents()
    assert page.org.status.text() == READ_ONLY_STATUS and not page.org.add_button.isEnabled()


def test_the_texts_of_the_organisation_windows_are_hebrew_but_for_product_names(
    ctx, company, section, latin_leftovers, qtbot
):  # the setup page and the editor are both in `section`
    ctx.log_in(company.head)
    section.reload()
    pick_person(section, "טל אבני")
    pick_unit(section, "מדור 1")
    assert latin_leftovers(section) == []
    login = LoginDialog(ctx.repo, None, org.Lockout(Clock()))
    key = KeyDialog("ABCD-EFGH-JKLM-NPQR")
    recovery = RecoveryDialog(ctx.repo, None, org.Lockout(Clock()))
    for dialog in (login, key, recovery):
        qtbot.addWidget(dialog)
        assert latin_leftovers(dialog) == [], dialog.windowTitle()


def test_the_buttons_of_the_section_keep_their_size_in_the_smallest_window_of_the_settings(ctx, company, qtbot):
    page = SettingsPage(ctx)
    qtbot.addWidget(page)
    ctx.log_in(company.head)
    page.resize(1100 - 40, 680 - 140)  # the minimum window less the margins and the header of the main window
    page.show()
    page.sections.setCurrentRow([title for title, _icon, _hint in SECTIONS].index("מבנה ארגוני ומשתמשים"))
    QApplication.processEvents()
    part = page.org
    for button in (part.add_button, part.move_button, part.delete_button, part.place_button, part.code_button, part.remove_button):
        assert button.isVisible() and button.width() >= button.sizeHint().width(), button.text()
        assert page.rect().contains(button.mapTo(page, button.rect().bottomRight())), button.text()
