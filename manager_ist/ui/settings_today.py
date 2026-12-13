"""The settings section "משימות להיום": the switch of the window, "אני" and a button that opens it now.

The window opens by itself once a day when a workspace is opened (`today_dialog.open_once_a_day`) unless it was
switched off, and a window that was switched off had no way back; here it is switched on again, "אני" (the person
whose tasks it lists) is chosen, and the window can be opened whenever the user wants. A logged-in user is "me",
so the choice is not offered to him. Both values are workspace preferences, shared with the window itself.
"""

from __future__ import annotations

from PySide6.QtWidgets import QCheckBox, QComboBox, QHBoxLayout, QPushButton, QVBoxLayout, QWidget

from manager_ist import today
from manager_ist.ui import today_dialog
from manager_ist.ui.app import icon
from manager_ist.ui.settings_lists import ErrorLine, caption, labelled

OPEN_TEXT = "פתיחת החלון עכשיו"
ME_FIXED = 'המשתמש שנכנס הוא "אני", ולכן אין צורך לבחור.'


class TodaySection(QWidget):
    def __init__(self, ctx, parent: QWidget | None = None):
        super().__init__(parent)
        self.ctx = ctx
        self.error = ErrorLine()
        self.switch_box = QCheckBox(today_dialog.SWITCH_TEXT)
        self.switch_box.toggled.connect(self._switched)
        self.me_combo = QComboBox()
        self.me_combo.setAccessibleName(today_dialog.ME_LABEL)
        self.me_combo.setMinimumWidth(220)
        self.me_combo.currentIndexChanged.connect(self._me_chosen)
        self.me_label = labelled(today_dialog.ME_LABEL, self.me_combo)
        self.me_note = caption(ME_FIXED)
        self.open_button = QPushButton(icon("bell"), OPEN_TEXT)
        self.open_button.clicked.connect(self._open)
        me_row = QHBoxLayout()
        me_row.addWidget(self.me_label)
        me_row.addWidget(self.me_combo)
        me_row.addStretch(1)
        buttons = QHBoxLayout()
        buttons.addWidget(self.open_button)
        buttons.addStretch(1)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        layout.addWidget(self.switch_box)
        layout.addLayout(me_row)
        layout.addWidget(self.me_note)
        layout.addLayout(buttons)
        layout.addWidget(self.error)
        layout.addStretch(1)
        self.reload()
        ctx.prefs_changed.connect(self.reload)  # the window itself switches the same preferences

    def reload(self) -> None:
        """Shows the stored switch, the people and the stored "me" (without saving anything)."""
        ctx = self.ctx
        for widget in (self.switch_box, self.me_combo):
            widget.blockSignals(True)
        self.switch_box.setChecked(bool(ctx.workspace.prefs.get(today.PREF_ENABLED, True)))
        self.me_combo.clear()
        self.me_combo.addItem(today_dialog.NO_ONE, None)
        for person in ctx.repo.list_people():
            self.me_combo.addItem(person["name"], person["id"])
        self.me_combo.setCurrentIndex(max(0, self.me_combo.findData(today_dialog.me_person_id(ctx))))
        for widget in (self.switch_box, self.me_combo):
            widget.blockSignals(False)
        chosen_here = ctx.me_person_id() is None  # a logged-in user is "me": nothing to choose
        self.me_label.setVisible(chosen_here)
        self.me_combo.setVisible(chosen_here)
        self.me_note.setVisible(not chosen_here)

    def _switched(self, checked: bool) -> None:
        with self.error.guard(undo=self.reload):
            self.ctx.set_pref(today.PREF_ENABLED, checked)

    def _me_chosen(self) -> None:
        with self.error.guard(undo=self.reload):
            self.ctx.set_pref(today.PREF_ME, self.me_combo.currentData())

    def _open(self) -> None:
        today_dialog.open_now(self.ctx, self.window())
