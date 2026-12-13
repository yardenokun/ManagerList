"""The window of an open workspace: sidebar on the right, header on top, the three pages in the middle.

The settings page is built the first time it is shown."""

from __future__ import annotations

import shiboken6
from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QCloseEvent, QIcon, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QDialog,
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

from manager_ist import APP_NAME, logic
from manager_ist.repo import UserError
from manager_ist.ui import excel_ui, login_dialog, person_report, today_dialog
from manager_ist.ui.app import COLORS, icon, resource_path, theme_name, toggle_theme
from manager_ist.ui.context import AppContext
from manager_ist.ui.dashboard import DashboardPage
from manager_ist.ui.settings_page import SettingsPage
from manager_ist.ui.tasks_page import NO_MENU_ARROW_QSS, TasksPage
from manager_ist.ui.widgets import MENU_MARK, SearchBox, error

STALE_TEXT = "חוברת לא מעודכנת - רענון"
TODAY_DELAY_MS = 1500  # "משימות להיום" opens this long after the window (the window is drawn and the user has seen it)
CHIP_TEXT_WIDTH = 190  # pixels: a longer line of the user chip is cut with "…" (the tooltip has it whole)


def _nav_style() -> str:
    """The stylesheet of the sidebar and header, in the colours of the current theme."""
    return f"""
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
        self.build()
        ctx.data_changed.connect(self._refresh_header)
        ctx.filters.changed.connect(self._sync_search)
        QShortcut(QKeySequence("Ctrl+N"), self, activated=lambda: ctx.edit_task(None, self))
        QShortcut(QKeySequence("Ctrl+F"), self, activated=lambda: self.search.setFocus())
        self.show_page(0)
        QTimer.singleShot(TODAY_DELAY_MS, self, self._show_today)

    def build(self) -> None:
        """Builds the sidebar, the header, the dashboard and the task page, in the colours of the current
        theme (the settings page is built the first time it is shown). Switching the theme builds them again
        (the old ones are deleted); what the user chose lives in the context."""
        self.setStyleSheet(_nav_style())
        self.dashboard = DashboardPage(self.ctx)
        self.tasks_page = TasksPage(self.ctx)
        self.settings_page: SettingsPage | None = None  # about 500 widgets that most sessions never need
        self.stack = QStackedWidget()
        for page in (self.dashboard, self.tasks_page):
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
        for button in (self.import_button, self.export_button):
            # Measured here, where the style sheet (its padding) applies. The layout takes a tool button for narrower than
            # that and squeezes it first when the header is tight: the text of the import button would be drawn as "…".
            button.setMinimumWidth(button.sizeHint().width())
        self._refresh_header()
        self._sync_search()  # after a theme switch the filters are still set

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
        title = QLabel(APP_NAME)
        title.setObjectName("subheading")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(logo)
        layout.addWidget(title)
        layout.addSpacing(12)
        self._nav = QButtonGroup(bar)  # deleted together with the sidebar when the theme changes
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
        dark = theme_name() == "dark"
        self.theme_button = QPushButton("מצב בהיר" if dark else "מצב כהה")
        self.theme_button.setObjectName("flat")
        self.theme_button.setIcon(icon("sun" if dark else "moon", COLORS["muted"]))
        self.theme_button.setToolTip("מעבר בין צבעי התוכנה הבהירים לאפור כהה")
        self.theme_button.clicked.connect(lambda: QTimer.singleShot(0, self, self._switch_theme))
        layout.addWidget(self.theme_button)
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

        self.user_button = QToolButton()  # who is logged in, and the way back to the login (only with a login)
        self.user_button.setObjectName("menuButton")
        self.user_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.user_button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
        user_menu = QMenu(self.user_button)
        user_menu.addAction("החלפת משתמש", self.switch_user)
        self.user_button.setMenu(user_menu)
        row.addWidget(self.user_button)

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

        self.stale_button = QPushButton(STALE_TEXT)  # short: the header must fit at the minimum width
        self.stale_button.setAccessibleName(STALE_TEXT)
        self.stale_button.setToolTip("חוברת העבודה לא מעודכנת - לחיצה מרעננת אותה")
        self.stale_button.setObjectName("flat")
        self.stale_button.setIcon(icon("refresh", COLORS["muted"]))
        self.stale_button.clicked.connect(self._refresh_workbook)
        row.addWidget(self.stale_button)

        self.search = SearchBox(placeholder="חיפוש משימות...")
        self.search.setMinimumWidth(100)  # the header must fit at the minimum window width with the stale button shown
        self.search.setMaximumWidth(260)
        self.search.text_changed.connect(lambda text: self.ctx.filters.set(text=text))
        row.addWidget(self.search)

        self.add_button = QPushButton(f"הוספת משימה {MENU_MARK}")  # a menu: new task, tasks from Excel, the Excel template
        self.add_button.setObjectName("primary")
        self.add_button.setAccessibleName("הוספת משימה")
        self.add_button.setIcon(icon("plus", COLORS["accent_text"]))
        self.add_button.setStyleSheet(NO_MENU_ARROW_QSS)
        self.add_button.setMenu(excel_ui.add_task_menu(self.ctx, self, QMenu(self.add_button)))  # dies with the header
        row.addWidget(self.add_button)

        self.import_button = self._menu_button("ייבוא", "file-import", self._import_actions())
        self.export_button = self._menu_button("ייצוא", "file-export", self._export_actions())
        row.addWidget(self.import_button)
        row.addWidget(self.export_button)
        return header

    def _menu_button(self, text: str, icon_name: str, actions: list[tuple[str, object]]) -> QToolButton:
        button = QToolButton()
        button.setObjectName("menuButton")
        button.setText(f"{text} {MENU_MARK}")  # the mark tells that a menu opens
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
            (excel_ui.IMPORT_TASKS_TEXT, lambda: excel_ui.import_tasks_dialog(self.ctx, self)),
            (excel_ui.TASKS_TEMPLATE_TEXT, lambda: excel_ui.save_tasks_template_dialog(self.ctx, self)),
        ]

    def _export_actions(self):
        return [
            ("ייצוא כל המשימות...", lambda: excel_ui.export_tasks_dialog(self.ctx, self, filtered=False)),
            ("ייצוא המשימות המסוננות...", lambda: excel_ui.export_tasks_dialog(self.ctx, self, filtered=True)),
            ("דוח משימות לאדם...", lambda: person_report.open_dialog(self.ctx, self)),
            ("רענון חוברת העבודה", self._refresh_workbook),
        ]

    # ------------------------------------------------------------------------------------- behaviour

    def show_page(self, index: int) -> None:
        if index == 2 and self.settings_page is None:
            self.settings_page = SettingsPage(self.ctx)  # reads the current data in its constructor
            self.stack.addWidget(self.settings_page)  # index 2: the stack holds the pages in sidebar order
        self.stack.setCurrentIndex(index)
        self._nav.button(index).setChecked(True)

    def _switch_theme(self) -> None:
        """Light <-> dark grey: deletes the old pages, restyles the application, then builds this window's
        pages again on the same page. It runs one turn of the event loop after the click, because the button
        that was clicked is one of the widgets deleted here."""
        if self._closed:
            return
        page = self.stack.currentIndex()
        for box in self.findChildren(SearchBox):
            box.flush()  # text typed a moment ago is sent now: its box (and the pause timer in it) dies below
        # Deleted before the restyle: setStyleSheet polishes every live widget, and these die a moment later.
        shiboken6.delete(self.takeCentralWidget())
        toggle_theme(QApplication.instance())
        self.build()
        self.centralWidget().show()  # the new pages appear now (a widget set later on a visible window waits a turn)
        self.show_page(page)
        self.theme_button.setFocus()  # the keyboard user is where they were: the same button, drawn again

    def _show_today(self) -> None:
        """"משימות להיום", once a day (a window that is closed meanwhile shows nothing)."""
        if not self._closed:
            today_dialog.open_once_a_day(self.ctx, self)

    def switch_user(self) -> None:
        """Back to the login: the pages are hidden while the code is asked, so nothing of the user who leaves stays
        in view (the window "משימות להיום" is a window of its own: it closes too). Giving up closes the workspace,
        as it does at its opening."""
        self.centralWidget().hide()
        for window in self.findChildren(QDialog, today_dialog.NAME):
            window.close()
        self.ctx.settings_unlocked = False
        if login_dialog.log_in(self.ctx.workspace, self):
            self.ctx.log_in(self.ctx.workspace.user_id)
            self.show_page(0)
            self.centralWidget().show()
        else:
            self.close_workspace()

    def _refresh_workbook(self) -> None:
        excel_ui.refresh_workbook_dialog(self.ctx, self)
        self._refresh_header()

    def _refresh_header(self) -> None:
        today = self.ctx.today()
        self.name_label.setText(self.ctx.repo.workspace_name())
        self.date_label.setText(f"יום {logic.weekday_name(today)}, {logic.fmt_date(today)}")
        self.setWindowTitle(f"{APP_NAME} - {self.ctx.repo.workspace_name()}")
        workbook = self.ctx.workspace.prefs["workbook"]
        self.stale_button.setVisible(
            bool(workbook.get("stale") and workbook.get("refreshed_at")) and self.ctx.sees_everything()
        )  # only one who sees every task can refresh it
        user = self.ctx.user
        self.stale_button.setText("" if user else STALE_TEXT)  # beside the user the header has room for its icon only
        self.user_button.setVisible(user is not None)
        if user is not None:
            rank = f" · דרגה {user.rank}" if user.rank else ""
            cut = self.user_button.fontMetrics().elidedText  # a long name must not push the chip out of the header
            first = cut(f"{user.role_label} · {user.unit_name}", Qt.TextElideMode.ElideRight, CHIP_TEXT_WIDTH)
            second = cut(f"{user.name}{rank}", Qt.TextElideMode.ElideRight, CHIP_TEXT_WIDTH)
            self.user_button.setText(f"{first}\n{second} {MENU_MARK}")
            self.user_button.ensurePolished()  # the style sheet's padding is part of the width that the text needs
            self.user_button.setFixedWidth(self.user_button.sizeHint().width())  # never squeezed to a few letters
            self.user_button.setToolTip(
                f"{user.role_label} · {user.unit_name} · {user.name}\nמי שמחובר כעת. אפשר לחזור למסך הכניסה ולהיכנס בקוד של משתמש אחר"
            )

    def _sync_search(self) -> None:
        if self.search.text() != self.ctx.filters.value.text and not self.search.pending():
            self.search.show_text(self.ctx.filters.value.text)

    def close_workspace(self, quit_app: bool = False) -> None:
        """Closes the workspace (a backup is made when data changed) and hands over to the launcher.

        With `quit_app` (the window's own close button) nothing is shown afterwards: the program ends."""
        if self._closed:
            return
        self._closed = True
        self.hide()  # first: a field that loses focus must not touch the connection that is about to close
        for window in self.findChildren(QDialog, today_dialog.NAME):
            window.close()  # it is not hidden with this window
        self.ctx.repo.on_change = None
        for timer in (*self.findChildren(QTimer), *self.ctx.findChildren(QTimer)):
            timer.stop()  # a redraw or a typed search still waiting must not read the database that is closing
        try:
            self.ctx.workspace.close()
        except UserError as problem:
            error(None, str(problem))
        self.ctx.deleteLater()
        if not quit_app:
            self.workspace_closed.emit()
        self.deleteLater()

    def closeEvent(self, event: QCloseEvent) -> None:
        """The close button ends the program; the workspace is closed first (so the last backup is made)."""
        self.close_workspace(quit_app=True)
        event.accept()
