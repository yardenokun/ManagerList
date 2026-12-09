"""Main shell: right-hand collapsible sidebar, top toolbar, banner area, page stack.

Only implemented pages are registered. The sidebar is placed first in the horizontal layout so that it appears
on the right under the application-wide right-to-left layout direction.
"""

from __future__ import annotations

from PySide6.QtCore import QByteArray, QSize, Qt
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QSizePolicy,
    QStackedWidget,
    QToolBar,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from researchmanager.core import workspace as ws
from researchmanager.i18n import t
from researchmanager.ui import flows, icons
from researchmanager.ui.pages.classification import ClassificationPage
from researchmanager.ui.pages.overview import OverviewPage
from researchmanager.ui.pages.people import PeoplePage
from researchmanager.ui.pages.projects import ProjectsPage
from researchmanager.ui.pages.tasks import TasksPage
from researchmanager.ui.pages.worktypes import WorkTypesPage

SIDEBAR_WIDE = 210
SIDEBAR_NARROW = 64

# (key, i18n label key, icon, page factory). Pages are added here as they are implemented.
PAGES = [
    ("overview", "nav.overview", "layout-dashboard", OverviewPage),
    ("projects", "nav.projects", "briefcase", ProjectsPage),
    ("tasks", "nav.tasks", "checklist", TasksPage),
    ("people", "nav.people", "users", PeoplePage),
    ("classification", "nav.classification", "tag", ClassificationPage),
    ("worktypes", "nav.worktypes", "route", WorkTypesPage),
]


class MainWindow(QMainWindow):
    def __init__(self, controller, session: ws.WorkspaceSession) -> None:
        super().__init__()
        self.controller = controller
        self.session = session
        self.setWindowTitle(t("main.window_title", name=session.info.name))
        self.resize(1280, 760)
        self.setMinimumSize(960, 600)

        central = QWidget()
        central.setObjectName("page")
        outer = QVBoxLayout(central)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self.setCentralWidget(central)

        self.banner = QFrame()
        self.banner.setObjectName("banner")
        banner_layout = QHBoxLayout(self.banner)
        banner_layout.setContentsMargins(16, 8, 16, 8)
        self.banner_label = QLabel()
        self.banner_label.setWordWrap(True)
        banner_layout.addWidget(self.banner_label)
        outer.addWidget(self.banner)

        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        outer.addLayout(body, 1)

        self.sidebar = QListWidget()
        self.sidebar.setObjectName("sidebar")
        self.sidebar.setIconSize(QSize(22, 22))
        self.sidebar.setFixedWidth(SIDEBAR_WIDE)
        self.sidebar.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.sidebar.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding)
        body.addWidget(self.sidebar)
        self.pages = QStackedWidget()
        body.addWidget(self.pages, 1)
        self._collapsed = False
        self._pages: dict[str, QWidget] = {}
        for key, label_key, icon_name, factory in PAGES:
            page = factory(controller, session)
            self.pages.addWidget(page)
            self._pages[key] = page
            item = QListWidgetItem(t(label_key))
            item.setData(Qt.ItemDataRole.UserRole, key)
            item.setData(Qt.ItemDataRole.UserRole + 1, icon_name)
            item.setToolTip(t(label_key))
            self.sidebar.addItem(item)
        self.sidebar.currentRowChanged.connect(self.pages.setCurrentIndex)
        self.sidebar.setCurrentRow(0)

        self._build_toolbar()
        self._apply_icons()
        self.refresh_banner()
        controller.theme_changed.connect(self._apply_icons)
        self._restore_geometry()

    # ------------------------------------------------------------------ toolbar
    def _build_toolbar(self) -> None:
        bar = QToolBar()
        bar.setMovable(False)
        bar.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        bar.setIconSize(QSize(20, 20))
        self.addToolBar(Qt.ToolBarArea.TopToolBarArea, bar)
        self.toggle_button = QToolButton()
        self.toggle_button.setToolTip(t("main.toggle_sidebar"))
        self.toggle_button.setAccessibleName(t("main.toggle_sidebar"))
        self.toggle_button.setAutoRaise(True)
        self.toggle_button.clicked.connect(self.toggle_sidebar)
        bar.addWidget(self.toggle_button)
        self.title_label = QLabel(self.session.info.name)
        self.title_label.setObjectName("subheading")
        self.title_label.setContentsMargins(8, 0, 8, 0)
        bar.addWidget(self.title_label)
        self.badge = QLabel(t("main.read_only_badge"))
        self.badge.setObjectName("muted")
        self.badge_action = bar.addWidget(self.badge)
        spacer = QWidget()
        spacer.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        bar.addWidget(spacer)
        self.backup_action = QAction(t("main.backup_now"), self)
        self.backup_action.setToolTip(t("overview.backup"))
        self.backup_action.triggered.connect(lambda: flows.backup_workspace(self.controller, self.session, self))
        bar.addAction(self.backup_action)
        self.close_action = QAction(t("main.close_workspace"), self)
        self.close_action.triggered.connect(self.controller.close_workspace)
        bar.addAction(self.close_action)
        self.backup_action.setEnabled(not self.session.read_only)
        self.badge_action.setVisible(self.session.read_only)

    def _apply_icons(self) -> None:
        for index in range(self.sidebar.count()):
            item = self.sidebar.item(index)
            item.setIcon(icons.icon(str(item.data(Qt.ItemDataRole.UserRole + 1)), size=22))
        self.toggle_button.setIcon(icons.icon("menu-2", size=22))
        self.backup_action.setIcon(icons.icon("device-floppy", size=20))
        self.close_action.setIcon(icons.icon("door-exit", size=20))

    def toggle_sidebar(self) -> None:
        self._collapsed = not self._collapsed
        self.sidebar.setFixedWidth(SIDEBAR_NARROW if self._collapsed else SIDEBAR_WIDE)
        for index in range(self.sidebar.count()):
            item = self.sidebar.item(index)
            key = str(item.data(Qt.ItemDataRole.UserRole))
            label = next(lk for k, lk, _i, _f in PAGES if k == key)
            item.setText("" if self._collapsed else t(label))

    # ------------------------------------------------------------------ banner
    def refresh_banner(self) -> None:
        info = self.session.info
        if info.origin == "imported_snapshot":
            text = t("common.snapshot_banner")
        elif info.archived and self.session.read_only:
            text = t("common.archived_banner")
        elif self.session.read_only:
            text = t("common.read_only_banner")
        else:
            text = ""
        self.banner_label.setText(text)
        self.banner.setVisible(bool(text))

    # ------------------------------------------------------------------ geometry / close
    def _restore_geometry(self) -> None:
        encoded = self.controller.settings.window.get("main_geometry")
        if isinstance(encoded, str) and encoded:
            self.restoreGeometry(QByteArray.fromBase64(encoded.encode("ascii")))

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt override
        self.controller.settings.window["main_geometry"] = bytes(self.saveGeometry().toBase64().data()).decode("ascii")
        self.controller.on_main_window_closed()
        super().closeEvent(event)

