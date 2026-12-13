"""The login: the small window that asks for the personal code when a workspace has users with codes, the window of a
forgotten code (it asks for the recovery key) and the window that shows a new recovery key once.

This is a view filter and not security (see org.py): the code decides which tasks are shown, nothing more.
"""

from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from manager_ist import org
from manager_ist.repo import UserError
from manager_ist.ui import widgets
from manager_ist.ui.widgets import LtrLabel, LtrLineEdit


def locked_text(seconds: int) -> str:
    """The wait after too many wrong codes, in words ("בעוד שנייה אחת" in the last second)."""
    wait = "שנייה אחת" if seconds == 1 else f"{seconds} שניות"
    return f"יותר מדי קודים שגויים ברצף. אפשר לנסות שוב בעוד {wait}."


def password_field(placeholder: str) -> QLineEdit:
    """A line that shows dots instead of what is typed."""
    field = QLineEdit()
    field.setEchoMode(QLineEdit.EchoMode.Password)
    field.setPlaceholderText(placeholder)
    field.setAccessibleName(placeholder)
    return field


def _problem_label() -> QLabel:
    label = QLabel()
    label.setObjectName("error")
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    label.hide()
    return label


def _buttons(dialog: QDialog, ok_text: str, ok_slot) -> tuple[QDialogButtonBox, QPushButton]:
    """The box with the main button (it calls `ok_slot`, not accept) and "ביטול"."""
    box = QDialogButtonBox()
    ok = box.addButton(ok_text, QDialogButtonBox.ButtonRole.AcceptRole)
    ok.setObjectName("primary")
    ok.setDefault(True)
    box.addButton("ביטול", QDialogButtonBox.ButtonRole.RejectRole)
    box.accepted.connect(ok_slot)
    box.rejected.connect(dialog.reject)
    return box, ok


class _Waiting(QDialog):
    """A dialog whose line of problems also counts down the wait of the lockout (one tick a second)."""

    def __init__(self, parent: QWidget | None, title: str, width: int, lockout: org.Lockout):
        super().__init__(parent)
        self.setWindowFlags(self.windowFlags() | Qt.WindowType.WindowMinMaxButtonsHint)
        self.setWindowTitle(title)
        self.setMinimumWidth(width)
        self.lockout = lockout
        self.problem = _problem_label()
        self._tick = QTimer(self)
        self._tick.timeout.connect(self._show_wait)

    def _show_problem(self, text: str) -> None:
        self.problem.setText(text)
        self.problem.show()

    def _show_wait(self) -> bool:
        """Says how long the login still waits; False (and nothing shown) when it does not."""
        left = self.lockout.wait_left()
        if left:
            self._show_problem(locked_text(left))
            if not self._tick.isActive():
                self._tick.start(1000)
        else:
            self._tick.stop()
            self.problem.hide()
        self._waiting_changed(bool(left))
        return bool(left)

    def _waiting_changed(self, waiting: bool) -> None:
        """What the dialog switches off while the login waits."""


class LoginDialog(_Waiting):
    """The code of a user. `user` is the person who typed it once the dialog was accepted. Wrong codes are counted
    by the lockout (after five in a row the login waits, and the wait grows)."""

    def __init__(self, repo, parent: QWidget | None = None, lockout: org.Lockout = org.LOGIN_LOCKOUT):
        super().__init__(parent, "קוד כניסה", 380, lockout)
        self.repo = repo
        self.user: org.OrgPerson | None = None
        self.field = password_field("קוד כניסה")
        self.forgot_button = QPushButton("שכחתי את הקוד")
        self.forgot_button.setObjectName("flat")
        self.forgot_button.setAutoDefault(False)  # Enter after a wrong code must press "כניסה", never open the recovery
        self.forgot_button.clicked.connect(self._forgot)
        buttons, self.enter_button = _buttons(self, "כניסה", self._try)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)
        layout.addWidget(QLabel("הקלידו את קוד הכניסה האישי שלכם."))
        layout.addWidget(self.field)
        layout.addWidget(self.problem)
        layout.addWidget(self.forgot_button, 0, Qt.AlignmentFlag.AlignLeading)
        layout.addWidget(buttons)
        self.field.setFocus()
        self._show_wait()  # the wait of an earlier try is still running

    def _waiting_changed(self, waiting: bool) -> None:
        self.field.setEnabled(not waiting)
        self.enter_button.setEnabled(not waiting)
        if not waiting:
            self.field.setFocus()

    def _try(self) -> None:
        if self._show_wait():
            return
        user = org.find_user_by_code(self.repo, self.field.text())
        if user is None:
            self.lockout.failed()
            self.field.selectAll()
            self.field.setFocus()
            if not self._show_wait():
                self._show_problem("הקוד שגוי")
            return
        self.lockout.succeeded()
        self.user = user
        self.accept()

    def _forgot(self) -> None:
        recovery = RecoveryDialog(self.repo, self, self.lockout)
        saved = recovery.exec() == QDialog.DialogCode.Accepted
        recovery.deleteLater()
        self._show_wait()
        if saved:
            self.field.clear()
            widgets.say(self, "הקוד החדש נשמר. הקלידו אותו כדי להיכנס.")


class RecoveryDialog(_Waiting):
    """A new code for a branch head, with the recovery key. Accepted once the new code was saved."""

    def __init__(self, repo, parent: QWidget | None = None, lockout: org.Lockout = org.LOGIN_LOCKOUT):
        super().__init__(parent, "שכחתי את הקוד", 460, lockout)
        self.repo = repo
        self.key = LtrLineEdit()
        self.key.setPlaceholderText("XXXX-XXXX-XXXX-XXXX")
        self.key.setAccessibleName("מפתח שחזור")
        self.head = QComboBox()
        self.head.setAccessibleName("ראש הענף")
        for person in org.branch_heads(repo):
            self.head.addItem(person.name, person.id)
        self.new = password_field("קוד חדש")
        self.again = password_field("הקלדה חוזרת של הקוד החדש")
        explanation = QLabel(
            "הקלידו את מפתח השחזור שהוצג כשהוגדר הקוד הראשון (באותיות לועזיות; גודל האותיות, מקפים ורווחים אינם משנים), "
            "ובחרו ראש ענף שיקבל קוד חדש. בלי המפתח ובלי קוד כניסה אי אפשר לערוך את המבנה הארגוני והמשתמשים."
        )
        explanation.setWordWrap(True)
        form = QFormLayout()
        form.setSpacing(8)
        form.addRow("מפתח שחזור:", self.key)
        form.addRow("ראש הענף:", self.head)
        form.addRow("קוד חדש:", self.new)
        form.addRow("הקלדה חוזרת:", self.again)
        buttons, self.save_button = _buttons(self, "שמירת הקוד החדש", self._save)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)
        layout.addWidget(explanation)
        layout.addLayout(form)
        layout.addWidget(self.problem)
        layout.addWidget(buttons)
        self.key.setFocus()
        self._show_wait()

    def _waiting_changed(self, waiting: bool) -> None:
        self.save_button.setEnabled(not waiting)

    def _save(self) -> None:
        if self._show_wait():
            return
        if not org.recovery_key_ok(self.repo, self.key.text()):
            self.lockout.failed()
            if not self._show_wait():
                self._show_problem("מפתח השחזור שגוי")
            return
        if self.head.currentData() is None:
            self._show_problem("אין ראש ענף בסביבת העבודה")
            return
        if self.new.text() != self.again.text():
            self._show_problem("שני הקודים החדשים אינם זהים")
            return
        try:
            org.recover_code(self.repo, self.key.text(), self.head.currentData(), self.new.text())
        except UserError as problem:
            self._show_problem(str(problem))
            return
        self.lockout.succeeded()
        self.accept()


class KeyDialog(QDialog):
    """Shows a new recovery key. It can be closed only with its button: the key is shown once and kept nowhere."""

    def __init__(self, key: str, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowFlags(self.windowFlags() | Qt.WindowType.WindowMinMaxButtonsHint)
        self.setWindowTitle("מפתח שחזור")
        self.setMinimumWidth(460)
        shown = LtrLabel(key)
        shown.setObjectName("subheading")
        shown.setStyleSheet("font-size: 18pt; font-weight: 600;")
        shown.setAlignment(Qt.AlignmentFlag.AlignCenter)
        shown.setMinimumHeight(48)
        explanation = QLabel(
            "זהו מפתח השחזור של סביבת העבודה. הוא מוצג פעם אחת בלבד ואינו נשמר בשום מקום (נשמר רק צופן שלו), "
            "ולכן אי אפשר להציג אותו שוב.\n\n"
            "שמרו אותו במקום בטוח. בעזרתו אפשר להגדיר קוד חדש לראש ענף ששכח את הקוד שלו. בלי המפתח ובלי קוד "
            "כניסה, אי אפשר לפתוח את סביבת העבודה מתוך התוכנה."
        )
        explanation.setWordWrap(True)
        self.saved_button = QPushButton("שמרתי את המפתח")
        self.saved_button.setObjectName("primary")
        self.saved_button.setDefault(True)
        self.saved_button.clicked.connect(self.accept)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)
        layout.addWidget(explanation)
        layout.addWidget(shown)
        layout.addWidget(self.saved_button, 0, Qt.AlignmentFlag.AlignLeading)

    def reject(self) -> None:
        """Escape and the close button do nothing: the key must be acknowledged."""


def show_recovery_key(parent: QWidget | None, key: str) -> None:
    """Shows the key until the user says he has saved it."""
    dialog = KeyDialog(key, parent)
    dialog.exec()
    dialog.deleteLater()


def log_in(workspace, parent: QWidget | None, lockout: org.Lockout = org.LOGIN_LOCKOUT) -> bool:
    """The gate of a workspace that was just opened: with users who have codes, asks for a code. True when the
    workspace may be shown (`workspace.user_id` is then the person who typed his code, or None when nobody has a
    code), False when the user gave up."""
    if not org.login_required(workspace.repo):
        workspace.user_id = None
        return True
    dialog = LoginDialog(workspace.repo, parent, lockout)
    accepted = dialog.exec() == QDialog.DialogCode.Accepted
    if accepted:
        workspace.user_id = dialog.user.id
    dialog.deleteLater()
    return accepted
