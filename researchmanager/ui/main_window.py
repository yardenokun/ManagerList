"""The window of an open workspace: sidebar on the right, header on top, the three pages in the middle."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QCloseEvent, QIcon, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMenu,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from researchmanager import logic
from researchmanager.repo import UserError
from researchmanager.ui import excel_ui
from researchmanager.ui.app import COLORS, icon, resource_path
from researchmanager.ui.context import AppContext
from researchmanager.ui.dashboard import DashboardPage
from researchmanager.ui.settings_page import SettingsPage
from researchmanager.ui.tasks_page import TasksPage
from researchmanager.ui.widgets import SearchBox, error

_NAV_STYLE = f"""
QFrame#sidebar {{ background: {COLORS["surface"]}; border-left: 1px solid {COLORS["border"]}; }}
QPushButton#nav {{ text-align: right; padding: 9px 14px; border: none; border-radius: 6px;
                   background: transparent; font-size: 11pt; }}
QPushButton#nav:hover {{ background: {COLORS["surface_alt"]}; }}
QPushButton#nav:checked {{ background: {COLORS["accent"]}; color: {COLORS["accent_text"]}; font-weight: 600; }}
QFrame#header {{ background: {COLORS["surface"]}; border-bottom: 1px solid {COLORS["border"]}; }}
QToolButton#menuButton {{ border: 1px solid {COLORS["border"]}; border-radius: 6px; background: {COLORS["surface"]};
                          padding: 6px 12px; min-height: 20px; }}
QToolButton#menuButton:hover {{ background: {COLORS["surface_alt"]}; }}
QToolButton#menuButton::menu-indicator {{ image: none; width: 0; }}
"""


class MainWindow(QMainWindow):
    """Shows one workspace. `workspace_closed` is emitted after the workspace was closed and the window hidden."""

    workspace_closed = Signal()

    def __init__(self, ctx: AppContext, parent: QWidget | None = None):
        super().__init__(parent)
        self.ctx = ctx
        self._closed = False
        self.setMinimumSize(1100, 680)
        self.setStyleSheet(_NAV_STYLE)

        self.dashboard = DashboardPage(ctx)
        self.tasks_page = TasksPage(ctx)
        self.settings_page = SettingsPage(ctx)
        self.stack = QStackedWidget()
        for page in (self.dashboard, self.tasks_page, self.settings_page):
            self.stack.addWidget(page)
        self.dashboard.open_tasks_requested.connect(lambda: self.show_page(1))

        root = QWidget()
        layout = QHBoxLayout(root)  # right-to-left application: the first widget is the rightmost
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self._build_sidebar())
        body = QVBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        body.addWidget(self._build_header())
        body.addWidget(self.stack, 1)
        layout.addLayout(body, 1)
        self.setCentralWidget(root)

        ctx.data_changed.connect(self._refresh_header)
        ctx.filters.changed.connect(self._sync_search)
        QShortcut(QKeySequence("Ctrl+N"), self, activated=lambda: ctx.edit_task(None, self))
        QShortcut(QKeySequence("Ctrl+F"), self, activated=self.search.setFocus)
        self.show_page(0)
        self._refresh_header()

    # ------------------------------------------------------------------------------------- layout

    def _build_sidebar(self) -> QFrame:
        bar = QFrame()
        bar.setObjectName("sidebar")
        bar.setFixedWidth(210)
        layout = QVBoxLayout(bar)
        layout.setContentsMargins(12, 16, 12, 12)
        layout.setSpacing(4)
        logo = QLabel()
        logo.setPixmap(QIcon(str(resource_path("app.ico"))).pixmap(56, 56))
        logo.setAlignment(Qt.AlignmentFlag.AlignCenter)
        title = QLabel("ResearchManager")
        title.setObjectName("subheading")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(logo)
        layout.addWidget(title)
        layout.addSpacing(12)
        self._nav = QButtonGroup(self)
        self._nav.setExclusive(True)
        for index, (text, icon_name) in enumerate(
            (("לוח בקרה", "layout-dashboard"), ("משימות", "list-details"), ("הגדרות", "settings"))
        ):
            button = QPushButton(text)
            button.setObjectName("nav")
            button.setCheckable(True)
            button.setIcon(icon(icon_name, COLORS["muted"]))
            button.clicked.connect(lambda _checked=False, i=index: self.show_page(i))
            self._nav.addButton(button, index)
            layout.addWidget(button)
        layout.addStretch(1)
        close = QPushButton("סגירת סביבת עבודה")
        close.setObjectName("flat")
        close.setIcon(icon("logout", COLORS["muted"]))
        close.clicked.connect(self.close_workspace)
        layout.addWidget(close)
        return bar

    def _build_header(self) -> QFrame:
        header = QFrame()
        header.setObjectName("header")
        row = QHBoxLayout(header)
        row.setContentsMargins(20, 10, 20, 10)
        row.setSpacing(10)

        names = QVBoxLayout()
        names.setSpacing(0)
        self.name_label = QLabel()
        self.name_label.setObjectName("heading")
        # a long workspace name is clipped instead of widening the whole window
        self.name_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.name_label.setMinimumWidth(120)
        self.date_label = QLabel()
        self.date_label.setObjectName("muted")
        names.addWidget(self.name_label)
        names.addWidget(self.date_label)
        row.addLayout(names, 1)

        self.stale_button = QPushButton("חוברת העבודה לא מעודכנת - רענון")
        self.stale_button.setObjectName("flat")
        self.stale_button.setIcon(icon("refresh", COLORS["muted"]))
        self.stale_button.clicked.connect(self._refresh_workbook)
        row.addWidget(self.stale_button)

        self.search = SearchBox(placeholder="חיפוש משימות...")
        self.search.setMinimumWidth(150)
        self.search.setMaximumWidth(260)
        self.search.text_changed.connect(lambda text: self.ctx.filters.set(text=text))
        row.addWidget(self.search)

        add = QPushButton("הוספת משימה")
        add.setObjectName("primary")
        add.setIcon(icon("plus", COLORS["accent_text"]))
        add.clicked.connect(lambda: self.ctx.edit_task(None, self))
        row.addWidget(add)

        row.addWidget(self._menu_button("ייבוא", "file-import", self._import_actions()))
        row.addWidget(self._menu_button("ייצוא", "file-export", self._export_actions()))
        return header

    def _menu_button(self, text: str, icon_name: str, actions: list[tuple[str, object]]) -> QToolButton:
        button = QToolButton()
        button.setObjectName("menuButton")
        button.setText(f"{text} \u25be")  # the small triangle tells that a menu opens
        button.setIcon(icon(icon_name, COLORS["muted"]))
        button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(button)
        for label, callback in actions:
            menu.addAction(label, callback)
        button.setMenu(menu)
        return button

    def _import_actions(self):
        return [
            ("ייבוא רשימת משימות מקובץ Excel...", lambda: excel_ui.import_tasks_dialog(self.ctx, self)),
            ("ייבוא פרויקט ומשימותיו מתבנית...", lambda: excel_ui.import_project_dialog(self.ctx, self)),
            ("שמירת תבנית לייבוא פרויקט...", lambda: excel_ui.save_import_template_dialog(self.ctx, self)),
        ]

    def _export_actions(self):
        return [
            ("ייצוא כל המשימות...", lambda: excel_ui.export_tasks_dialog(self.ctx, self, filtered=False)),
            ("ייצוא המשימות המסוננות...", lambda: excel_ui.export_tasks_dialog(self.ctx, self, filtered=True)),
            ("רענון חוברת העבודה", self._refresh_workbook),
        ]

    # ------------------------------------------------------------------------------------- behaviour

    def show_page(self, index: int) -> None:
        self.stack.setCurrentIndex(index)
        self._nav.button(index).setChecked(True)

    def _refresh_workbook(self) -> None:
        excel_ui.refresh_workbook_dialog(self.ctx, self)
        self._refresh_header()

    def _refresh_header(self) -> None:
        today = self.ctx.today()
        self.name_label.setText(self.ctx.repo.workspace_name())
        self.date_label.setText(f"יום {logic.weekday_name(today)}, {logic.fmt_date(today)}")
        self.setWindowTitle(f"ResearchManager - {self.ctx.repo.workspace_name()}")
        workbook = self.ctx.workspace.prefs["workbook"]
        self.stale_button.setVisible(bool(workbook.get("stale") and workbook.get("refreshed_at")))

    def _sync_search(self) -> None:
        if self.search.text() != self.ctx.filters.value.text:
            self.search.setText(self.ctx.filters.value.text)

    def close_workspace(self, quit_app: bool = False) -> None:
        """Closes the workspace (a backup is made when data changed) and hands over to the launcher.

        With `quit_app` (the window's own close button) nothing is shown afterwards: the program ends."""
        if self._closed:
            return
        self._closed = True
        self.hide()  # first: a field that loses focus must not touch the connection that is about to close
        self.ctx.repo.on_change = None
        try:
            self.ctx.workspace.close()
        except UserError as problem:
            error(None, str(problem))
        self.ctx.deleteLater()
        if not quit_app:
            self.workspace_closed.emit()
        self.deleteLater()

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802 - Qt override
        """The close button ends the program; the workspace is closed first (so the last backup is made)."""
        self.close_workspace(quit_app=True)
        event.accept()
