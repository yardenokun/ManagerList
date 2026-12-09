"""FormDialog: the base for every editor dialog (person, category, project, task, type, field, stage ...).

Subclasses add rows with ``add_row`` and implement two hooks:

* ``validate() -> str | None``: cheap client-side checks; return a Hebrew message or ``None``.
* ``perform_save() -> None``: call the service layer. A raised ``RMError`` (``ValidationError`` ...) keeps the dialog
  open and shows ``error.user_message()`` inline; anything else propagates (it is a bug, not a user mistake).

``accept`` runs both; ``reject`` asks before throwing away edits. In a read-only session the dialog shows its data
with every input disabled and a Close button only.
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractButton,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from researchmanager.errors import RMError
from researchmanager.i18n import t
from researchmanager.ui import dialogs
from researchmanager.ui.widgets.pickers import ChoiceCombo, NullableDateEdit


class FormDialog(QDialog):
    def __init__(
        self,
        title: str,
        *,
        parent: QWidget | None = None,
        save_text: str | None = None,
        read_only: bool = False,
        min_width: int = 480,
        intro: str = "",
        confirm_discard: bool = True,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumWidth(min_width)
        self.setModal(True)
        self.read_only = read_only
        self.confirm_discard = confirm_discard
        self._dirty = False
        self._required: list[tuple[QWidget, str]] = []
        self._inputs: list[QWidget] = []
        root = QVBoxLayout(self)
        root.setSpacing(12)
        if intro:
            intro_label = QLabel(intro)
            intro_label.setObjectName("muted")
            intro_label.setWordWrap(True)
            root.addWidget(intro_label)
        self.form = QFormLayout()
        self.form.setHorizontalSpacing(16)
        self.form.setVerticalSpacing(10)
        self.form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        root.addLayout(self.form)
        self.body = QVBoxLayout()
        root.addLayout(self.body)
        self.read_only_label = QLabel(t("form.read_only_hint"))
        self.read_only_label.setObjectName("muted")
        self.read_only_label.setWordWrap(True)
        self.read_only_label.setVisible(read_only)
        root.addWidget(self.read_only_label)
        self.error_label = QLabel()
        self.error_label.setObjectName("error")
        self.error_label.setWordWrap(True)
        self.error_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.error_label.setVisible(False)
        root.addWidget(self.error_label)
        self.buttons = QDialogButtonBox()
        if read_only:
            self.save_button: QAbstractButton | None = None
            close = self.buttons.addButton(t("common.close"), QDialogButtonBox.ButtonRole.RejectRole)
            close.setDefault(True)
        else:
            self.save_button = self.buttons.addButton(save_text or t("common.save"), QDialogButtonBox.ButtonRole.AcceptRole)
            self.save_button.setObjectName("primary")
            self.save_button.setDefault(True)
            self.buttons.addButton(t("common.cancel"), QDialogButtonBox.ButtonRole.RejectRole)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        root.addWidget(self.buttons)

    # ------------------------------------------------------------------ building
    def add_row(self, label: str, widget: QWidget, *, required: bool = False, hint: str = "") -> QWidget:
        """Add ``label: widget`` (label already translated). Required rows get a "*" and are checked on save."""
        text = t("form.required_label", label=label) if required else label
        if hint:
            holder = QWidget()
            column = QVBoxLayout(holder)
            column.setContentsMargins(0, 0, 0, 0)
            column.setSpacing(2)
            column.addWidget(widget)
            hint_label = QLabel(hint)
            hint_label.setObjectName("muted")
            hint_label.setWordWrap(True)
            column.addWidget(hint_label)
            self.form.addRow(text, holder)
        else:
            self.form.addRow(text, widget)
        if required:
            self._required.append((widget, label))
        self.track(widget)
        return widget

    def add_widget(self, widget: QWidget) -> QWidget:
        """Full-width content below the form rows (tables, previews ...)."""
        self.body.addWidget(widget)
        return widget

    def track(self, widget: QWidget) -> None:
        """Mark the dialog dirty when *widget* changes; disabled in read-only mode."""
        self._inputs.append(widget)
        if self.read_only:
            widget.setEnabled(False)
        mark = self._mark_dirty
        if isinstance(widget, QLineEdit):
            widget.textChanged.connect(lambda _t: mark())
        elif isinstance(widget, QPlainTextEdit):
            widget.textChanged.connect(mark)
        elif isinstance(widget, (QSpinBox, QDoubleSpinBox)):
            widget.valueChanged.connect(lambda _v: mark())
        elif isinstance(widget, QCheckBox):
            widget.toggled.connect(lambda _c: mark())
        elif isinstance(widget, ChoiceCombo):
            widget.value_changed.connect(lambda _v: mark())
        elif isinstance(widget, QComboBox):
            widget.currentIndexChanged.connect(lambda _i: mark())
        elif isinstance(widget, NullableDateEdit):
            widget.changed.connect(mark)
        elif hasattr(widget, "value_changed"):  # colour/icon pickers and other composite inputs
            widget.value_changed.connect(lambda _v: mark())

    # ------------------------------------------------------------------ state
    def _mark_dirty(self) -> None:
        self._dirty = True
        self.clear_error()

    def mark_clean(self) -> None:
        """Call after filling the widgets with existing values (initial population is not an edit)."""
        self._dirty = False

    def is_dirty(self) -> bool:
        return self._dirty

    def set_error(self, text: str) -> None:
        self.error_label.setText(text)
        self.error_label.setVisible(bool(text))

    def clear_error(self) -> None:
        self.set_error("")

    # ------------------------------------------------------------------ hooks
    def validate(self) -> str | None:
        return None

    def perform_save(self) -> None:
        raise NotImplementedError

    def _missing_required(self) -> bool:
        for widget, _label in self._required:
            if isinstance(widget, QLineEdit) and not widget.text().strip():
                return True
            if isinstance(widget, QPlainTextEdit) and not widget.toPlainText().strip():
                return True
            if isinstance(widget, ChoiceCombo) and widget.value() is None:
                return True
            if isinstance(widget, NullableDateEdit) and widget.date_iso() is None:
                return True
        return False

    # ------------------------------------------------------------------ Qt
    def accept(self) -> None:
        if self.read_only:
            super().reject()
            return
        self.clear_error()
        if self._missing_required():
            self.set_error(t("error.required"))
            return
        problem = self.validate()
        if problem:
            self.set_error(problem)
            return
        try:
            self.perform_save()
        except RMError as error:
            self.set_error(error.user_message())
            return
        self._dirty = False
        super().accept()

    def reject(self) -> None:
        if self._dirty and self.confirm_discard and not self.read_only:
            if not dialogs.confirm(
                self,
                t("form.unsaved_text"),
                title=t("form.unsaved_title"),
                yes=t("form.discard"),
                no=t("form.keep_editing"),
            ):
                return
        super().reject()
