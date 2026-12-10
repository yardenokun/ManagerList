"""Helpers of the workflow designer UI tests (plain module, imported by name; fixtures are imported into the test
modules because ``tests/conftest.py`` is not ours).

The designer opens real modal dialogs (``dialog.exec()``, ``ui.dialogs.confirm`` ...) which would block a test forever.
``ScriptedUi`` replaces every one of them:

* ``QDialog.exec`` runs the next script registered with ``ui.script(fn)`` (``fn(dialog)`` fills the form and calls
  ``accept()`` / ``reject()`` like a user would) and returns the dialog's result; an UNSCRIPTED dialog fails the test
  at once with a clear message instead of hanging;
* ``dialogs.confirm`` answers from ``ui.confirm_answers`` (default: yes) and records the question;
* ``dialogs.info`` / ``warn`` / ``show_error`` / ``choose`` record what was shown;
* ``dialogs.pick_open_file`` / ``pick_save_file`` return ``ui.open_path`` / ``ui.save_path``.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QAbstractButton, QApplication, QDialog, QPlainTextEdit

from researchmanager.core import workflow_defs as wd
from researchmanager.errors import RMError
from researchmanager.ui import dialogs
from researchmanager.ui.editors.workflow_designer import WorkflowDesigner


@dataclass
class ScriptedUi:
    """Everything the designer would have asked a person, answered by the test."""

    confirm_answers: list[bool] = field(default_factory=list)
    confirm_default: bool = True
    confirms: list[str] = field(default_factory=list)
    infos: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    errors: list[BaseException] = field(default_factory=list)
    scripts: list[Callable[[QDialog], None]] = field(default_factory=list)
    dialogs_run: list[QDialog] = field(default_factory=list)
    open_path: str | None = None
    save_path: str | None = None
    open_requests: list[tuple] = field(default_factory=list)  # (title, filter) of every "open file" question
    save_requests: list[tuple] = field(default_factory=list)  # (title, suggested name, filter) of every "save as"

    def script(self, fn: Callable[[QDialog], None]) -> None:
        """The next modal dialog the code under test opens is handed to ``fn``."""
        self.scripts.append(fn)

    def answer(self, *answers: bool) -> None:
        self.confirm_answers.extend(answers)

    def error_messages(self) -> list[str]:
        return [e.user_message() if isinstance(e, RMError) else str(e) for e in self.errors]

    # the fakes ---------------------------------------------------------------------------------------------
    def _exec(self, dialog: QDialog) -> int:
        assert self.scripts, f"unscripted modal dialog: {type(dialog).__name__} ({dialog.windowTitle()})"
        self.dialogs_run.append(dialog)
        self.scripts.pop(0)(dialog)
        return int(dialog.result())

    def _confirm(self, parent, text, *args, **kwargs) -> bool:
        self.confirms.append(text)
        return self.confirm_answers.pop(0) if self.confirm_answers else self.confirm_default

    def _info(self, parent, text, *args, **kwargs) -> None:
        self.infos.append(text)

    def _warn(self, parent, text, *args, **kwargs) -> None:
        self.warnings.append(text)

    def _show_error(self, parent, error, *args, **kwargs) -> None:
        self.errors.append(error)

    def _pick_open(self, parent, settings, kind, title, name_filter, *args, **kwargs):
        self.open_requests.append((title, name_filter))
        return self.open_path

    def _pick_save(self, parent, settings, kind, title, default_name, name_filter, *args, **kwargs):
        self.save_requests.append((title, default_name, name_filter))
        return self.save_path


@pytest.fixture
def ui(monkeypatch):
    """The scripted replacement of every modal (see the module docstring), active for one test."""
    scripted = ScriptedUi()
    monkeypatch.setattr(QDialog, "exec", lambda self: scripted._exec(self))
    monkeypatch.setattr(dialogs, "confirm", scripted._confirm)
    monkeypatch.setattr(dialogs, "info", scripted._info)
    monkeypatch.setattr(dialogs, "warn", scripted._warn)
    monkeypatch.setattr(dialogs, "show_error", scripted._show_error)
    monkeypatch.setattr(dialogs, "pick_open_file", scripted._pick_open)
    monkeypatch.setattr(dialogs, "pick_save_file", scripted._pick_save)
    return scripted


@pytest.fixture
def make_designer(controller, qtbot, ui):
    """``make(session, definition_id=None, size=(1100, 700))`` -> a shown ``WorkflowDesigner``."""

    def make(session, definition_id: int | None = None, size: tuple[int, int] = (1100, 700)) -> WorkflowDesigner:
        designer = WorkflowDesigner(controller, session)
        qtbot.addWidget(designer)
        designer.resize(*size)
        designer.show()
        if definition_id is not None:
            designer.set_definition(definition_id)
        return designer

    return make


# ------------------------------------------------------------------------------------------------ form helpers


def set_plain(box: QPlainTextEdit, text: str) -> None:
    box.setPlainText(text)


def fill(dialog: QDialog, **fields) -> None:
    """Set the named widgets of ``dialog`` (attribute name -> text / bool / value) like a person typing."""
    for attribute, value in fields.items():
        widget = getattr(dialog, attribute)
        if isinstance(widget, QAbstractButton):
            widget.setChecked(value)
        elif hasattr(widget, "setPlainText"):
            widget.setPlainText(value)
        elif hasattr(widget, "setText"):
            widget.setText(value)
        elif hasattr(widget, "set_value"):
            widget.set_value(value)
        else:
            widget.setValue(value)


def fill_and_accept(**fields):
    """A dialog script: ``fill`` the form then press the save button."""

    def run(dialog: QDialog) -> None:
        fill(dialog, **fields)
        dialog.accept()

    return run


def tries(seen: list, *attempts: dict):
    """A dialog script of a person who gets it wrong first: for each attempt fill the fields and press save, noting
    in ``seen`` the inline error the dialog shows afterwards ('' when it saved). Stops at the first save that works;
    when none does the person gives up (cancel; the "discard changes?" question is answered by ``ui``)."""

    def run(dialog: QDialog) -> None:
        for fields in attempts:
            fill(dialog, **fields)
            dialog.accept()
            seen.append(dialog.error_label.text())
            if dialog.result() == QDialog.DialogCode.Accepted:
                return
        dialog.reject()

    return run


def cancel(dialog: QDialog) -> None:
    dialog.reject()


def press(widget, key, modifiers=Qt.KeyboardModifier.NoModifier) -> None:
    """A real key press delivered to ``widget`` (shortcuts included)."""
    QTest.keyClick(widget, key, modifiers)


def wait_until(predicate: Callable[[], bool], timeout: float = 3.0) -> bool:
    """Process events until ``predicate()`` holds (True) or ``timeout`` seconds pass (False)."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        QApplication.processEvents()
        if predicate():
            return True
        QTest.qWait(10)
    return bool(predicate())


def focus(widget) -> None:
    """Give ``widget`` the keyboard focus inside an active window (shortcuts only fire for the focused window)."""
    window = widget.window()
    window.activateWindow()
    assert wait_until(window.isActiveWindow), "the test window did not become active"
    widget.setFocus()
    assert QApplication.focusWidget() is widget


# ------------------------------------------------------------------------------------------------ data helpers


def stage_names(designer: WorkflowDesigner) -> list[str]:
    desc = designer.description()
    return [s.name for s in desc.stages] if desc else []


def listed_names(designer: WorkflowDesigner) -> list[str]:
    """The names in the stage list as shown (visible rows, top to bottom)."""
    table = designer.stage_panel.table
    return [table.item(r, 1).text() for r in range(table.rowCount()) if not table.isRowHidden(r)]


def stage_by_name(designer: WorkflowDesigner, name: str):
    desc = designer.description()
    return next(s for s in desc.stages if s.name == name)


def draft_description(session, definition_id: int):
    info = wd.get_definition(session.conn, definition_id)
    return wd.describe_version(session.conn, info.draft_version_id)


def published_path(tmp_path: Path, name: str = "תבנית.yaml") -> str:
    return str(tmp_path / name)


# ------------------------------------------------------------------------------------------------ user actions


def click(widget) -> None:
    """A real left click on an enabled, visible widget (nothing happens when it is disabled, like for a person)."""
    QTest.mouseClick(widget, Qt.MouseButton.LeftButton)


def type_search(designer: WorkflowDesigner, text: str) -> None:
    designer.search.setText(text)
    designer.search.flush()


def finding_codes(designer: WorkflowDesigner) -> list[str]:
    return [f.code for f in designer.findings()]


def stage_id_of(designer: WorkflowDesigner, key: str) -> int:
    stage = designer.description().stage(key)
    assert stage is not None, key
    return stage.id


def add_stage_via_ui(designer: WorkflowDesigner, ui: ScriptedUi, name: str, **fields) -> str:
    """Press "add stage", fill the dialog and save; returns the stable key of the new (now selected) stage."""
    ui.script(fill_and_accept(name_edit=name, **fields))
    click(designer.stage_panel.add_button)
    key = designer.selected_stage_key()
    assert key is not None and designer.selected_stage().name == name.strip()
    return key


def add_transition_via_ui(designer: WorkflowDesigner, ui: ScriptedUi, source: str, target: str, kind: str = "advance",
                          **fields) -> None:
    """The transitions tab: "add transition", pick the stages (by key) and kind, save."""
    designer.show_tab("transitions")
    ui.script(fill_and_accept(from_combo=stage_id_of(designer, source), to_combo=stage_id_of(designer, target),
                              kind_combo=kind, **fields))
    click(designer.transitions_panel.add_button)


def transition_rows(designer: WorkflowDesigner) -> list[tuple[str, str, str]]:
    """(from name, to name, kind) of the rows in the transitions table, top to bottom."""
    table = designer.transitions_panel.table
    return [(table.item(r, 0).text(), table.item(r, 1).text(), table.item(r, 2).text()) for r in range(table.rowCount())]


def panel_names(panel, column: int = 1) -> list[str]:
    table = panel.table
    return [table.item(r, column).text() for r in range(table.rowCount())]
