"""Hebrew localization acceptance for every screen: Hebrew-only app text, RTL, no clipping, full registry coverage."""

from __future__ import annotations

import importlib
import inspect
import pkgutil
import re

import pytest
from PySide6.QtWidgets import QMessageBox, QWidget

import researchmanager.ui
import screens
import uicheck
from researchmanager.errors import RMError, WorkspaceError
from researchmanager.i18n.he import STRINGS
from researchmanager.ui import dialogs

ALL = [(cls, i, fn) for cls, fns in screens.SCREENS.items() for i, fn in enumerate(fns)]


@pytest.fixture
def env(controller, make_workspace):
    path = make_workspace("מחלקת מחקר — ניסויים")
    e = screens.ScreenEnv(controller=controller, workspace=path, sessions=[])
    yield e
    for s in e.sessions:
        s.close()


def ui_widget_classes() -> set[str]:
    found = set()
    for mod in pkgutil.walk_packages(researchmanager.ui.__path__, "researchmanager.ui."):
        module = importlib.import_module(mod.name)
        for name, cls in inspect.getmembers(module, inspect.isclass):
            if issubclass(cls, QWidget) and cls.__module__ == module.__name__:
                found.add(name)
    return found


def test_every_ui_widget_class_is_registered_in_the_screen_registry():
    missing = ui_widget_classes() - set(screens.SCREENS) - screens.EXEMPT
    assert not missing, f"unregistered UI classes (add them to tests/screens.py): {sorted(missing)}"


@pytest.mark.parametrize(("cls", "idx", "factory"), ALL, ids=[f"{c}-{i}" for c, i, _ in ALL])
def test_screen_has_hebrew_only_text_and_rtl_layout(env, rtl_app, cls, idx, factory):
    widget = factory(env)
    widget.resize(1100, 700)
    widget.show()
    rtl_app.processEvents()
    try:
        assert latin_free(widget) == []
        assert uicheck.direction_violations(widget) == []
        assert uicheck.collect_texts(widget), "screen exposes no text at all - walker is not reaching widgets"
    finally:
        widget.close()
        widget.deleteLater()


def latin_free(widget):
    return uicheck.latin_violations(uicheck.collect_texts(widget))


@pytest.mark.parametrize(("cls", "idx", "factory"), ALL, ids=[f"{c}-{i}" for c, i, _ in ALL])
def test_screen_text_is_not_clipped_at_supported_sizes(env, rtl_app, cls, idx, factory):
    for size in ((1366, 700), (1920, 1000)):
        widget = factory(env)
        widget.resize(*size)
        widget.show()
        rtl_app.processEvents()
        try:
            assert uicheck.clipped_widgets(widget) == [], f"{cls} at {size}"
        finally:
            widget.close()
            widget.deleteLater()
            for session in env.sessions:  # the workspace lock is held until the session closes
                session.close()
            env.sessions.clear()


def test_main_window_sidebar_is_on_the_right_in_rtl(env, rtl_app):
    window = screens.main_window(env)
    window.resize(1280, 760)
    window.show()
    rtl_app.processEvents()
    try:
        assert window.sidebar.geometry().center().x() > window.pages.geometry().center().x()
        assert window.sidebar.geometry().right() >= window.width() - 2
    finally:
        window.close()


def test_walker_catches_english_text(rtl_app):
    """Self-test of the checker: it must flag Latin text (otherwise the screens passing proves nothing)."""
    from PySide6.QtWidgets import QPushButton, QVBoxLayout

    w = QWidget()
    layout = QVBoxLayout(w)
    layout.addWidget(QPushButton("Save"))
    w.setToolTip("Click here")
    assert len(latin_free(w)) == 2
    w2 = QWidget()
    QVBoxLayout(w2).addWidget(QPushButton("שמירה"))
    assert latin_free(w2) == []


def capture_boxes(monkeypatch):
    boxes = []

    def fake_exec(self):
        boxes.append(self)
        return 0

    monkeypatch.setattr(QMessageBox, "exec", fake_exec)
    return boxes


def test_message_boxes_and_all_error_dialogs_are_hebrew(rtl_app, monkeypatch):
    boxes = capture_boxes(monkeypatch)
    dialogs.info(None, STRINGS["common.empty"])
    dialogs.warn(None, STRINGS["common.empty"])
    dialogs.confirm(None, STRINGS["common.empty"])
    dialogs.choose(None, STRINGS["common.empty"], [(STRINGS["common.ok"], 1)])
    for key in [k for k in STRINGS if k.startswith("error.")]:
        code = key.split(".", 1)[1]
        params = {"found": 2, "supported": 1, "drive": "Q", "length": 300, "limit": 259}
        # area catalogs add their own placeholders ({state_label}, {field} ...): supply a dummy for each one
        params |= {name: "דוגמה" for name in re.findall(r"\{([a-z_]+)\}", STRINGS[key]) if name not in params}
        err = WorkspaceError(code, **params)
        # a catalog placeholder nobody supplies would silently degrade to the generic "unexpected" text
        assert err.user_message() != STRINGS["error.unexpected"] or code == "unexpected", code
        dialogs.show_error(None, err)
    dialogs.show_error(None, RuntimeError("boom"))  # unexpected: generic Hebrew text + English technical detail only
    assert len(boxes) > 20
    for box in boxes:
        texts = [("box.title", box.windowTitle()), ("box.text", box.text())] + [("button", b.text()) for b in box.buttons()]
        assert uicheck.latin_violations(texts) == [], [b.text() for b in box.buttons()]
    unexpected = boxes[-1]
    assert unexpected.detailedText().startswith("RuntimeError")  # technical details live only in the details pane
    assert "RuntimeError" not in unexpected.text()


def test_unknown_error_codes_never_show_english(rtl_app):
    assert RMError("totally_unknown_code").user_message() == STRINGS["error.unexpected"]
