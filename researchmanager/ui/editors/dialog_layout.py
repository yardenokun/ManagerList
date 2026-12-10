"""Layout helpers for the tall editor dialogs: keep the buttons and the error line in view, scroll the rest.

``FormDialog`` stacks all its rows in one column, which for a field or work type with many controls is taller than
a 1366x768 screen at 125 / 150 % scale. ``make_body_scrollable`` moves the form rows and the body into a scroll
area (the error line and the buttons stay below it, always visible); ``fit_to_screen`` sizes the dialog to its whole
content, but never taller than the screen. ``finish_dialog`` is the one call every editor dialog ends its
constructor with (scrolling, look of disabled inputs, first focus, size).

Keyboard and screen reader rules the helpers keep for the dialogs:

* the dialog opens with the cursor in its first input (``FormDialog`` builds the buttons first, so Qt would
  otherwise start on "שמירה");
* the scroll area is not a Tab stop (the rows inside are, and scroll into view by themselves);
* ``add_named_row`` names every input for a screen reader, also those wrapped with a hint (a ``QFormLayout`` label is
  the buddy of the wrapper, not of the input).
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QFrame, QScrollArea, QVBoxLayout, QWidget

from researchmanager.ui.widgets.forms import FormDialog
from researchmanager.ui.widgets.metadata_inputs import disabled_input_css, scrollbar_margins

MIN_SCROLL_HEIGHT = 240
SCREEN_MARGIN = 120  # title bar, task bar and some air


def plain_error_line(dialog: FormDialog) -> None:
    """Show the inline error as plain text. Service messages quote user-defined names (a field called ``<b>x</b>``);
    as rich text a name with an ``<img>`` tag would even make Qt load the path it names."""
    dialog.error_label.setTextFormat(Qt.TextFormat.PlainText)


def name_input(widget: QWidget, name: str) -> None:
    """Give an input the accessible name ``name``. Composite inputs name their focusable part (``NumberInput`` and
    ``DateInput`` have ``set_accessible_name``); everything else is named itself."""
    setter = getattr(widget, "set_accessible_name", None)
    if callable(setter):
        setter(name)
    else:
        widget.setAccessibleName(name)


def add_named_row(
    dialog: FormDialog, label: str, widget: QWidget, *, required: bool = False, hint: str = ""
) -> QWidget:
    """``dialog.add_row`` plus the accessible name of the input (the row label without its required mark)."""
    dialog.add_row(label, widget, required=required, hint=hint)
    name_input(widget, label)
    return widget


def make_body_scrollable(dialog: FormDialog) -> QScrollArea:
    """Wrap ``dialog.form`` and ``dialog.body`` in a scroll area; returns it. Call once, after the rows exist."""
    root = dialog.layout()
    assert isinstance(root, QVBoxLayout)
    index = root.indexOf(dialog.form)
    content = QWidget()
    column = QVBoxLayout(content)
    column.setContentsMargins(*scrollbar_margins())
    column.setSpacing(12)
    for layout in (dialog.form, dialog.body):
        root.removeItem(layout)
        column.addLayout(layout)
    column.addStretch(1)
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QFrame.Shape.NoFrame)
    scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)  # not a Tab stop: no name, no focus indicator, nothing to do there
    scroll.setMinimumHeight(MIN_SCROLL_HEIGHT)
    scroll.setWidget(content)
    scroll.viewport().setAutoFillBackground(False)
    content.setAutoFillBackground(False)
    root.insertWidget(index, scroll, 1)
    return scroll


def _needed_height(dialog: FormDialog, scroll: QScrollArea, width: int) -> int:
    """The dialog height at which ``scroll`` shows its whole content when the dialog is ``width`` wide.

    Qt caps a scroll area's size hint at 24 lines of text, so ``dialog.sizeHint()`` is never taller than about 530 px;
    the dialog's own layout is asked for everything around the scroll area, and the content layout for its height at
    the width the scroll area will really have (word-wrapped hints are taller when they are narrower)."""
    root = dialog.layout()
    assert root is not None
    chrome = (root.totalHeightForWidth(width) if root.hasHeightForWidth() else root.sizeHint().height()) - scroll.sizeHint().height()
    margins = root.contentsMargins()
    frame = 2 * scroll.frameWidth()
    inner = width - margins.left() - margins.right() - frame - scroll.verticalScrollBar().sizeHint().width()
    body = scroll.widget().layout()
    assert body is not None
    body_height = body.totalHeightForWidth(inner) if body.hasHeightForWidth() else body.sizeHint().height()
    return chrome + body_height + frame


def fit_to_screen(dialog: FormDialog, scroll: QScrollArea | None = None) -> None:
    """Open at the size of the whole content (``scroll`` is the body's scroll area), but never taller than the
    available screen: a dialog that has to scroll uses all the height it may."""
    screen = QGuiApplication.primaryScreen()
    limit = screen.availableGeometry().height() - SCREEN_MARGIN if screen is not None else 600
    width = max(dialog.sizeHint().width(), dialog.minimumWidth())
    height = _needed_height(dialog, scroll, width) if scroll is not None else dialog.sizeHint().height()
    dialog.resize(width, max(min(height, limit), dialog.minimumSizeHint().height()))


def finish_dialog(dialog: FormDialog, first_input: QWidget) -> QScrollArea:
    """The last step of an editor dialog's constructor: scrolling body, disabled inputs that look disabled, the
    cursor in ``first_input`` and the size."""
    scroll = make_body_scrollable(dialog)
    dialog.setStyleSheet(disabled_input_css())
    first_input.setFocus()
    fit_to_screen(dialog, scroll)
    return scroll
