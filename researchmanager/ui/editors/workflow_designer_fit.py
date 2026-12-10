"""Making the designer's dialogs fit small screens.

A top-level widget that is shown without an explicit size is sized to its ``sizeHint`` but never beyond two thirds of
the screen. The tall dialogs of the designer (stage, transition, gate, publish, import ...) are taller than that on a
laptop screen with display scaling, and Qt then squeezes their rows below the height of a line of text. Two helpers:

* ``make_scrollable(dialog)`` moves everything of a ``FormDialog`` above its error line into a scroll area. The
  dialog's own size hint becomes the (bounded) hint of the scroll area, so it opens at a sensible size and scrolls
  when the screen is smaller than the content. The inline error line and the buttons stay outside the scroll area:
  a refusal is never scrolled out of sight.
* ``fit_tab_pages(tabs)`` gives a ``QTabWidget`` the height its tallest page needs at the current width. A tab widget
  does not pass "height for width" on, so wrapped labels in its pages would otherwise be cut off.

No text, no state: layout code only.
"""

from __future__ import annotations

from PySide6.QtWidgets import QFrame, QScrollArea, QStyle, QTabWidget, QVBoxLayout, QWidget

from researchmanager.ui.widgets.forms import FormDialog


def make_scrollable(dialog: FormDialog) -> QScrollArea:
    """Move the intro, the form rows and the body of ``dialog`` into a scroll area (call at the end of ``__init__``)."""
    root = dialog.layout()
    assert isinstance(root, QVBoxLayout)
    moving = root.indexOf(dialog.error_label)  # everything above the error line scrolls
    content = QWidget()
    inner = QVBoxLayout(content)
    inner.setContentsMargins(0, 0, 0, 0)
    inner.setSpacing(root.spacing())
    for _ in range(moving):
        item = root.takeAt(0)
        if item.widget() is not None:
            inner.addWidget(item.widget())
        elif item.layout() is not None:
            item.layout().setParent(None)  # a layout taken out of one layout may be added to another
            inner.addLayout(item.layout())
    inner.addStretch(1)
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QFrame.Shape.NoFrame)
    scroll.setWidget(content)
    content.setAutoFillBackground(False)  # the dialog's own background shows through
    scroll.viewport().setAutoFillBackground(False)
    root.insertWidget(0, scroll, 1)
    dialog.scroll_area = scroll  # type: ignore[attr-defined]
    return scroll


def fit_tab_pages(tabs: QTabWidget) -> None:
    """Set the minimum height of ``tabs`` to what its tallest page needs at the width it has now."""
    if tabs.count() == 0 or tabs.width() <= 0:
        return
    frame = tabs.style().pixelMetric(QStyle.PixelMetric.PM_DefaultFrameWidth)
    page_width = max(tabs.width() - 2 * frame, 1)
    need = 0
    for index in range(tabs.count()):
        layout = tabs.widget(index).layout()
        if layout is not None:
            need = max(need, layout.totalHeightForWidth(page_width), layout.minimumSize().height())
    bar = tabs.tabBar().sizeHint().height()
    tabs.setMinimumHeight(need + bar + 2 * frame + 4)


__all__ = ["fit_tab_pages", "make_scrollable"]
