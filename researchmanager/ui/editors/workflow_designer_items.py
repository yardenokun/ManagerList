"""Editors of the things a stage is made of: checklist steps, deliverables and required fields.

``StepDialog`` / ``DeliverableDialog`` create or edit one item through ``core.workflow_defs``; ``RequiredFieldsDialog``
replaces the stage's required custom fields (``set_required_fields``, atomic) from the fields of the work types the
definition is linked to. All three keep themselves open with the service's Hebrew message on a refusal.
"""

from __future__ import annotations

from collections.abc import Sequence

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QDoubleSpinBox,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QWidget,
)

from researchmanager.core import workflow_defs as wd
from researchmanager.core.workflow_defs_model import DeliverableInfo, StageInfo, StepTemplateInfo
from researchmanager.core.workspace import WorkspaceSession
from researchmanager.core.worktypes import field_type_label
from researchmanager.i18n import t
from researchmanager.ui.editors.workflow_designer_ops import FieldOption
from researchmanager.ui.editors.workflow_designer_fit import make_scrollable
from researchmanager.ui.widgets.forms import FormDialog

NO_WEIGHT = 0.0  # the spin box minimum: shows "no weight"
WEIGHT_MAX = 1_000_000.0


def _description_box() -> QPlainTextEdit:
    box = QPlainTextEdit()
    box.setFixedHeight(72)
    box.setTabChangesFocus(True)
    return box


class StepDialog(FormDialog):
    """Create (``step=None``) or edit a checklist step template of a stage. ``step_id`` is set after saving."""

    def __init__(
        self,
        session: WorkspaceSession,
        *,
        stage_id: int,
        step: StepTemplateInfo | None = None,
        position: int | None = None,
        read_only: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        title = t("wfd.step_dialog.edit_title") if step else t("wfd.step_dialog.new_title")
        super().__init__(title, parent=parent, read_only=read_only, min_width=480, intro=t("wfd.step_dialog.intro"))
        self.session = session
        self.stage_id = stage_id
        self.step = step
        self.position = position
        self.step_id: int | None = step.id if step else None
        self.name_edit = self.add_row(t("wfd.step_dialog.name"), QLineEdit(), required=True)
        self.name_edit.setMaxLength(wd.NAME_MAX)
        self.description = self.add_row(t("wfd.step_dialog.description"), _description_box())
        self.weight = QDoubleSpinBox()
        self.weight.setDecimals(3)
        self.weight.setRange(NO_WEIGHT, WEIGHT_MAX)
        self.weight.setSpecialValueText(t("wfd.step_dialog.no_weight"))
        self.weight.setAccessibleName(t("wfd.step_dialog.weight"))
        self.add_row(t("wfd.step_dialog.weight"), self.weight, hint=t("wfd.step_dialog.weight_hint"))
        if step is not None:
            self.name_edit.setText(step.name)
            self.description.setPlainText(step.description or "")
            self.weight.setValue(step.weight if step.weight is not None else NO_WEIGHT)
        self._weight_touched = False
        self.weight.valueChanged.connect(lambda _value: setattr(self, "_weight_touched", True))
        self.mark_clean()
        self.name_edit.setFocus()

    def perform_save(self) -> None:
        weight = self.weight.value()
        values: dict[str, object] = {"description": self.description.toPlainText()}
        if self.step is None or self._weight_touched:
            # an untouched weight is left alone: the spin box rounds to three decimals and caps huge values
            values["weight"] = None if weight <= NO_WEIGHT else weight
        if self.step is None:
            self.step_id = wd.add_step_template(
                self.session, self.stage_id, self.name_edit.text(), position=self.position, **values
            )
        else:
            wd.update_step_template(self.session, self.step.id, name=self.name_edit.text(), **values)
            self.step_id = self.step.id


class DeliverableDialog(FormDialog):
    """Create (``deliverable=None``) or edit a deliverable of a stage. ``deliverable_id`` is set after saving."""

    def __init__(
        self,
        session: WorkspaceSession,
        *,
        stage_id: int,
        deliverable: DeliverableInfo | None = None,
        position: int | None = None,
        read_only: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        title = t("wfd.deliverable_dialog.edit_title") if deliverable else t("wfd.deliverable_dialog.new_title")
        super().__init__(title, parent=parent, read_only=read_only, min_width=480,
                         intro=t("wfd.deliverable_dialog.intro"))
        self.session = session
        self.stage_id = stage_id
        self.deliverable = deliverable
        self.position = position
        self.deliverable_id: int | None = deliverable.id if deliverable else None
        self.name_edit = self.add_row(t("wfd.deliverable_dialog.name"), QLineEdit(), required=True)
        self.name_edit.setMaxLength(wd.NAME_MAX)
        self.description = self.add_row(t("wfd.deliverable_dialog.description"), _description_box())
        self.required = QCheckBox(t("wfd.deliverable_dialog.required"))
        self.required.setChecked(True)
        self.add_row(t("wfd.deliverable_dialog.required_label"), self.required,
                     hint=t("wfd.deliverable_dialog.required_hint"))
        if deliverable is not None:
            self.name_edit.setText(deliverable.name)
            self.description.setPlainText(deliverable.description or "")
            self.required.setChecked(deliverable.required)
        self.mark_clean()
        self.name_edit.setFocus()

    def perform_save(self) -> None:
        values = {"description": self.description.toPlainText(), "required": self.required.isChecked()}
        if self.deliverable is None:
            self.deliverable_id = wd.add_deliverable(
                self.session, self.stage_id, self.name_edit.text(), position=self.position, **values
            )
        else:
            wd.update_deliverable(self.session, self.deliverable.id, name=self.name_edit.text(), **values)
            self.deliverable_id = self.deliverable.id


class RequiredFieldsDialog(FormDialog):
    """Tick the custom fields that must be filled before the stage completes.

    ``options`` come from ``workflow_designer_ops.field_options``: the live fields of the linked work types plus the
    requirements the stage already holds that are no longer offered (shown flagged, so removing them is explicit).
    ``selected_ids`` is set after saving.
    """

    def __init__(
        self,
        session: WorkspaceSession,
        stage: StageInfo,
        options: Sequence[FieldOption],
        *,
        linked_names: Sequence[str] = (),
        read_only: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(t("wfd.fields_dialog.title"), parent=parent, read_only=read_only, min_width=520,
                         intro=RequiredFieldsDialog._intro(linked_names))
        self.session = session
        self.stage = stage
        self.selected_ids: list[int] = [o.field_id for o in options if o.required]
        self.list = QListWidget()
        self.list.setAccessibleName(t("wfd.fields_dialog.list_name"))
        self.list.setMinimumHeight(180)
        for option in options:
            self.list.addItem(self._item(option))
        self.add_widget(self.list)
        self.empty_label = QLabel(t("wfd.fields_dialog.empty"))
        self.empty_label.setObjectName("muted")
        self.empty_label.setWordWrap(True)
        self.empty_label.setVisible(not options)
        self.add_widget(self.empty_label)
        self.list.itemChanged.connect(lambda _item: self._mark_dirty())
        self.list.setEnabled(not read_only)
        make_scrollable(self)
        self.mark_clean()

    @staticmethod
    def _intro(linked_names: Sequence[str]) -> str:
        if linked_names:
            return t("wfd.fields_dialog.intro_linked", types=t("wfd.list_join").join(linked_names))
        return t("wfd.fields_dialog.intro_unlinked")

    @staticmethod
    def _item(option: FieldOption) -> QListWidgetItem:
        text = t("wfd.fields_dialog.option", label=option.label, type=field_type_label(option.data_type),
                 work_type=option.work_type_name)
        if option.unavailable:
            text = t("wfd.fields_dialog.unavailable", text=text)
        elif not option.linked:
            text = t("wfd.fields_dialog.unlinked", text=text)
        item = QListWidgetItem(text)
        item.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
        item.setCheckState(Qt.CheckState.Checked if option.required else Qt.CheckState.Unchecked)
        item.setData(Qt.ItemDataRole.UserRole, option.field_id)
        item.setToolTip(text)
        return item

    def checked_ids(self) -> list[int]:
        """Field ids ticked right now, in list order."""
        return [
            int(self.list.item(i).data(Qt.ItemDataRole.UserRole))
            for i in range(self.list.count())
            if self.list.item(i).checkState() == Qt.CheckState.Checked
        ]

    def perform_save(self) -> None:
        ids = self.checked_ids()
        wd.set_required_fields(self.session, self.stage.id, ids)
        self.selected_ids = ids
