"""Qt-owned UI strings are Hebrew: qtbase_he.qm plus our gap translator (which must not shadow it)."""

from __future__ import annotations

import re

import pytest
from PySide6.QtCore import QCoreApplication, Qt
from PySide6.QtWidgets import QApplication, QDialogButtonBox, QLineEdit, QMessageBox

from researchmanager.i18n.qt_gaps import GAPS
from researchmanager.ui.app import configure_application

HEBREW = re.compile(r"[֐-׿]")


@pytest.fixture(scope="module")
def app():
    instance = QApplication.instance() or QApplication([])
    configure_application(instance)
    return instance


def tr(context, text):
    return QCoreApplication.translate(context, text)


def test_layout_is_rtl_and_locale_is_hebrew(app):
    from PySide6.QtCore import QLocale

    assert app.layoutDirection() == Qt.LayoutDirection.RightToLeft
    assert QLocale().language() == QLocale.Language.Hebrew


def test_untranslated_strings_pass_through_instead_of_going_blank(app):
    assert tr("SomeUnknownContext", "untranslated text") == "untranslated text"


def test_gap_entries_are_hebrew_and_cover_known_holes(app):
    for key, value in GAPS.items():
        assert HEBREW.search(value), key
        assert tr(*key) == value


@pytest.mark.parametrize(
    ("context", "text"),
    [("QPlatformTheme", "OK"), ("QPlatformTheme", "Cancel"), ("QLineEdit", "&Copy"), ("QLineEdit", "&Paste"),
     ("QLineEdit", "Select All"), ("QWidgetTextControl", "&Undo")],
)
def test_qtbase_translations_still_apply(app, context, text):
    assert HEBREW.search(tr(context, text))


def test_standard_buttons_are_hebrew(app):
    box = QDialogButtonBox(
        QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel | QDialogButtonBox.StandardButton.Yes
        | QDialogButtonBox.StandardButton.No | QDialogButtonBox.StandardButton.Save
    )
    texts = [b.text() for b in box.buttons()]
    assert texts and all(HEBREW.search(t) for t in texts), texts


def test_line_edit_context_menu_is_hebrew(app):
    edit = QLineEdit("שלום")
    menu = edit.createStandardContextMenu()
    labels = [a.text() for a in menu.actions() if a.text()]
    assert labels and all(HEBREW.search(label) for label in labels), labels


def test_message_box_details_button_is_hebrew(app):
    box = QMessageBox()
    box.setText("x")
    box.setDetailedText("d")
    texts = [b.text() for b in box.buttons()]
    assert texts and all(HEBREW.search(t) or t == "" for t in texts), texts
