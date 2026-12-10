"""ClassificationPage: categories, subjects, tags, priorities and status labels, one tab each.

Everything is user-defined and independent: a category (subject, tag, priority, status label) belongs to the record
that carries it, so a purchasing task inside an R&D project stays "purchasing". Renaming, recolouring, reordering or
archiving a value never touches the records that already use it; archived values stay readable but cannot be
assigned to new records.

The page owns no state besides what is on screen: every tab reloads from the database after each mutation, and the
whole page reloads whenever it is shown again or its window is activated again (other pages may have changed how
often a value is used). A runtime theme switch recolours icons, chips and the local styles of every tab.
"""

from __future__ import annotations

from PySide6.QtCore import QEvent, QRectF
from PySide6.QtGui import QColor, QPainter, QPen, QShowEvent
from PySide6.QtWidgets import QTabBar, QTabWidget, QWidget

from researchmanager.core import workspace as ws
from researchmanager.i18n import t
from researchmanager.ui import theme
from researchmanager.ui.widgets.classification_common import ClassificationTab
from researchmanager.ui.widgets.classification_lists import SPECS, NamedItemsTab
from researchmanager.ui.widgets.classification_status import StatusLabelsTab
from researchmanager.ui.widgets.classification_subjects import SubjectsTab
from researchmanager.ui.widgets.page_scaffold import PageScaffold

# Logical (right-to-left) order: the first tab sits at the right edge.
TAB_KEYS = ("category", "subject", "tag", "priority", "status")
RING_WIDTH = 2


class FocusRingTabBar(QTabBar):
    """A tab bar that shows where the keyboard is: the stock one paints nothing at all when it has the focus."""

    def paintEvent(self, event) -> None:  # noqa: ANN001, N802 - Qt override
        super().paintEvent(event)
        if not self.hasFocus() or self.currentIndex() < 0:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor(theme.current().accent), RING_WIDTH))
        inset = RING_WIDTH / 2 + 1
        painter.drawRoundedRect(QRectF(self.tabRect(self.currentIndex())).adjusted(inset, inset, -inset, -inset), 6, 6)
        painter.end()


class ClassificationTabs(QTabWidget):
    """The tab strip of the page, with a visible keyboard focus."""

    def __init__(self) -> None:
        super().__init__()
        self.setTabBar(FocusRingTabBar())


class ClassificationPage(PageScaffold):
    def __init__(self, controller, session: ws.WorkspaceSession, parent: QWidget | None = None) -> None:
        super().__init__(t("nav.classification"), session, parent, subtitle=t("clsui.subtitle"))
        self.controller = controller
        self.subtitle.setWordWrap(True)
        self.tabs = ClassificationTabs()
        self.tabs.setAccessibleName(t("clsui.tabs"))
        self._tabs: dict[str, ClassificationTab] = {
            "category": NamedItemsTab(self, SPECS["category"]),
            "subject": SubjectsTab(self),
            "tag": NamedItemsTab(self, SPECS["tag"]),
            "priority": NamedItemsTab(self, SPECS["priority"]),
            "status": StatusLabelsTab(self),
        }
        for key in TAB_KEYS:
            self.tabs.addTab(self._tabs[key], t(f"clsui.tab.{key}"))
        self.body.addWidget(self.tabs, 1)
        for tab in self._tabs.values():
            tab.arrange_focus()
        self.refresh_guards()
        theme_changed = getattr(controller, "theme_changed", None)
        if theme_changed is not None:
            theme_changed.connect(self.refresh_theme)

    # ------------------------------------------------------------------ access
    def tab(self, key: str) -> ClassificationTab:
        """The tab widget for ``category`` / ``subject`` / ``tag`` / ``priority`` / ``status``."""
        return self._tabs[key]

    def show_tab(self, key: str) -> ClassificationTab:
        tab = self._tabs[key]
        self.tabs.setCurrentWidget(tab)
        return tab

    def current_tab(self) -> ClassificationTab:
        widget = self.tabs.currentWidget()
        assert isinstance(widget, ClassificationTab)
        return widget

    # ------------------------------------------------------------------ refresh
    def refresh(self) -> None:
        """Reload every tab from the database (selections, searches and expanded branches are kept)."""
        for tab in self._tabs.values():
            tab.refresh()
        self.refresh_guards()

    def refresh_theme(self) -> None:
        """The theme changed at run time: every tab recolours its icons and local styles, then reloads."""
        for tab in self._tabs.values():
            tab.retheme()
        self.tabs.tabBar().update()
        self.refresh_guards()

    def showEvent(self, event: QShowEvent) -> None:  # noqa: N802 - Qt override
        super().showEvent(event)
        self.refresh()

    def event(self, event: QEvent) -> bool:
        if event.type() == QEvent.Type.WindowActivate and self.isVisible():
            self.refresh()  # back from another window or a dialog: the data may have changed meanwhile
        return super().event(event)
