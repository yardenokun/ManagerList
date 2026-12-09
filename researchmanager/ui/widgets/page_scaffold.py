"""PageScaffold: the common frame of every work page (heading, action row, body) plus read-only handling.

Mutating controls are registered with ``add_button(..., mutating=True)`` or ``guard``; ``refresh_guards`` re-applies
"enabled only when the workspace is writable AND the control's own condition holds" after every selection change.
"""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from researchmanager.i18n import t
from researchmanager.ui import icons


def _always() -> bool:
    return True


class PageScaffold(QWidget):
    def __init__(self, title: str, session, parent: QWidget | None = None, *, subtitle: str = "") -> None:
        super().__init__(parent)
        self.setObjectName("page")
        self.session = session
        self._guards: list[tuple[QWidget, Callable[[], bool], bool, str]] = []
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 24, 24, 24)
        root.setSpacing(12)
        header = QHBoxLayout()
        header.setSpacing(12)
        titles = QVBoxLayout()
        titles.setSpacing(2)
        self.heading = QLabel(title)
        self.heading.setObjectName("heading")
        titles.addWidget(self.heading)
        self.subtitle = QLabel(subtitle)
        self.subtitle.setObjectName("muted")
        self.subtitle.setVisible(bool(subtitle))
        titles.addWidget(self.subtitle)
        header.addLayout(titles, 1)
        self.header_actions = QHBoxLayout()
        self.header_actions.setSpacing(8)
        header.addLayout(self.header_actions)
        root.addLayout(header)
        self.toolbar = QHBoxLayout()
        self.toolbar.setSpacing(8)
        root.addLayout(self.toolbar)
        self.body = QVBoxLayout()
        self.body.setSpacing(12)
        root.addLayout(self.body, 1)

    # ------------------------------------------------------------------ controls
    def add_button(
        self,
        text: str,
        callback: Callable[[], None] | None = None,
        *,
        icon: str | None = None,
        primary: bool = False,
        mutating: bool = True,
        tooltip: str = "",
        condition: Callable[[], bool] | None = None,
        header: bool = False,
    ) -> QPushButton:
        """Add a push button to the toolbar (or the header). Mutating buttons are disabled in read-only sessions."""
        button = QPushButton(text)
        if icon:
            button.setIcon(icons.icon(icon, size=18, color=None))
        if primary:
            button.setObjectName("primary")
        if tooltip:
            button.setToolTip(tooltip)
        if callback is not None:
            button.clicked.connect(lambda _checked=False: callback())
        (self.header_actions if header else self.toolbar).addWidget(button)
        self.guard(button, condition, mutating=mutating)
        return button

    def add_stretch(self) -> None:
        self.toolbar.addStretch(1)

    def add_toolbar_widget(self, widget: QWidget, stretch: int = 0) -> QWidget:
        self.toolbar.addWidget(widget, stretch)
        return widget

    def guard(self, widget: QWidget, condition: Callable[[], bool] | None = None, *, mutating: bool = True) -> None:
        """Enable *widget* only while ``condition()`` holds and, if *mutating*, only in a writable session."""
        check = condition or _always
        self._guards.append((widget, check, mutating, widget.toolTip()))
        self._apply(widget, check, mutating, widget.toolTip())

    def _apply(self, widget: QWidget, condition: Callable[[], bool], mutating: bool, base_tooltip: str) -> None:
        blocked = mutating and self.read_only
        widget.setEnabled(condition() and not blocked)
        if mutating:
            widget.setToolTip(t("widgets.read_only_tooltip") if blocked else base_tooltip)

    def refresh_guards(self) -> None:
        """Re-evaluate every registered condition (call after selection or data changes)."""
        for widget, condition, mutating, base_tooltip in self._guards:
            self._apply(widget, condition, mutating, base_tooltip)

    @property
    def read_only(self) -> bool:
        return bool(getattr(self.session, "read_only", False))


def master_detail(master: QWidget, detail: QWidget, *, master_share: int = 2, detail_share: int = 3) -> QSplitter:
    """Horizontal splitter: *master* first. Under the RTL layout the first widget sits on the right."""
    splitter = QSplitter(Qt.Orientation.Horizontal)
    splitter.setChildrenCollapsible(False)
    splitter.addWidget(master)
    splitter.addWidget(detail)
    splitter.setStretchFactor(0, master_share)
    splitter.setStretchFactor(1, detail_share)
    return splitter
