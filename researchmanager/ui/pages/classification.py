"""ClassificationPage: categories, subjects, tags, priorities and status labels, one tab each.

Everything is user-defined and independent: a category (subject, tag, priority, status label) belongs to the record
that carries it, so a purchasing task inside an R&D project stays "purchasing". Renaming, recolouring, reordering or
archiving a value never touches the records that already use it; archived values stay readable but cannot be
assigned to new records.

The page owns no state besides what is on screen: every tab reloads from the database after each mutation, and the
whole page reloads whenever it is shown again (other pages may have changed how often a value is used).
"""

from __future__ import annotations

from PySide6.QtGui import QShowEvent
from PySide6.QtWidgets import QTabWidget, QWidget

from researchmanager.core import workspace as ws
from researchmanager.i18n import t
from researchmanager.ui.widgets.classification_common import ClassificationTab
from researchmanager.ui.widgets.classification_lists import SPECS, NamedItemsTab
from researchmanager.ui.widgets.classification_status import StatusLabelsTab
from researchmanager.ui.widgets.classification_subjects import SubjectsTab
from researchmanager.ui.widgets.page_scaffold import PageScaffold

# Logical (right-to-left) order: the first tab sits at the right edge.
TAB_KEYS = ("category", "subject", "tag", "priority", "status")


class ClassificationPage(PageScaffold):
    def __init__(self, controller, session: ws.WorkspaceSession, parent: QWidget | None = None) -> None:
        super().__init__(t("nav.classification"), session, parent, subtitle=t("clsui.subtitle"))
        self.controller = controller
        self.subtitle.setWordWrap(True)
        self.tabs = QTabWidget()
        self.tabs.setAccessibleName(t("clsui.tabs"))
        self.tabs.setDocumentMode(False)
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
        self.refresh_guards()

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

    def showEvent(self, event: QShowEvent) -> None:  # noqa: N802 - Qt override
        super().showEvent(event)
        self.refresh()
