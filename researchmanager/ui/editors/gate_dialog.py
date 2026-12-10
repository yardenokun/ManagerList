"""``GateDialog``: create or edit a gate (approval / checklist / deliverable check) of a stage.

A gate belongs to a stage and guards entering it or leaving it (``applies_on``); a transition is guarded by the exit
gates of its source and the entry gates of its target. The dialog therefore offers *placements*: (label, stage id,
applies_on) triples. For a stage's gates tab the placements are "on exit" / "on entry" of that stage, for a transition
they are "on exit from the source" and "on entry to the target".

Overrides: ``allow_override`` is the ONLY place where passing an unmet gate is permitted, and the runtime then demands
a reason and records who and when. The dialog states that ("מעקף מותר רק עם סיבה").
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from PySide6.QtWidgets import QCheckBox, QLabel, QLineEdit, QPlainTextEdit, QWidget

from researchmanager.core import workflow_defs as wd
from researchmanager.core.workflow_defs_model import GATE_KINDS, GateInfo
from researchmanager.core.workspace import WorkspaceSession
from researchmanager.i18n import t
from researchmanager.ui import theme
from researchmanager.ui.editors import workflow_designer_text as txt
from researchmanager.ui.editors.workflow_designer_fit import make_scrollable
from researchmanager.ui.widgets.forms import FormDialog
from researchmanager.ui.widgets.pickers import ChoiceCombo

Placement = tuple[str, int, str]  # (display label, stage id, applies_on)


def placement_value(stage_id: int, applies_on: str) -> str:
    """The value a placement carries in its combo box ("12:exit"; a tuple would come back from Qt as a list)."""
    return f"{stage_id}:{applies_on}"


def parse_placement(value: str) -> tuple[int, str]:
    stage_id, _, applies_on = value.partition(":")
    return int(stage_id), applies_on


class GateDialog(FormDialog):
    """Create (``gate=None``) or edit a gate. ``gate_id`` is set after a successful save.

    ``deliverable_counts`` maps stage id -> number of deliverables the stage defines, for the warning that a
    deliverable-check gate on a stage without deliverables blocks publishing.
    """

    def __init__(
        self,
        session: WorkspaceSession,
        *,
        placements: Sequence[Placement],
        gate: GateInfo | None = None,
        deliverable_counts: Mapping[int, int] | None = None,
        position: int | None = None,
        read_only: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        title = t("wfd.gate_dialog.edit_title") if gate else t("wfd.gate_dialog.new_title")
        super().__init__(title, parent=parent, read_only=read_only, min_width=560, intro=t("wfd.gate_dialog.intro"))
        self.session = session
        self.gate = gate
        self.position = position
        self.deliverable_counts = dict(deliverable_counts or {})
        self.gate_id: int | None = gate.id if gate else None
        self.where_combo = ChoiceCombo()
        self.where_combo.set_items(
            [(label, placement_value(stage_id, applies_on)) for label, stage_id, applies_on in placements]
        )
        self.where_combo.setAccessibleName(t("wfd.gate_dialog.where"))
        self.add_row(t("wfd.gate_dialog.where"), self.where_combo, required=True)
        self.kind_combo = ChoiceCombo()
        self.kind_combo.set_items([(txt.gate_kind_label(k), k) for k in GATE_KINDS])
        self.kind_combo.setAccessibleName(t("wfd.gate_dialog.kind"))
        self.add_row(t("wfd.gate_dialog.kind"), self.kind_combo)
        self.kind_hint = QLabel()
        self.kind_hint.setObjectName("muted")
        self.kind_hint.setWordWrap(True)
        self.form.addRow("", self.kind_hint)
        self.name_edit = self.add_row(t("wfd.gate_dialog.name"), QLineEdit(), required=True)
        self.name_edit.setMaxLength(wd.NAME_MAX)
        self.description = QPlainTextEdit()
        self.description.setFixedHeight(64)
        self.description.setTabChangesFocus(True)
        self.add_row(t("wfd.gate_dialog.description"), self.description)
        self.approver = self.add_row(t("wfd.gate_dialog.approver"), QLineEdit(), hint=t("wfd.gate_dialog.approver_hint"))
        self.approver.setMaxLength(wd.NAME_MAX)
        self.override = QCheckBox(t("wfd.gate_dialog.override"))
        self.add_row(t("wfd.gate_dialog.override_label"), self.override, hint=t("wfd.gate_dialog.override_hint"))
        self.deliverable_warning = QLabel()
        self.deliverable_warning.setWordWrap(True)
        self.deliverable_warning.setVisible(False)
        self.body.addWidget(self.deliverable_warning)
        if gate is not None:
            self.where_combo.set_value(placement_value(gate.stage_id, gate.applies_on))
            self.kind_combo.set_value(gate.kind)
            self.name_edit.setText(gate.name)
            self.description.setPlainText(gate.description or "")
            self.approver.setText(gate.approver_label or "")
            self.override.setChecked(gate.allow_override)
        for combo in (self.where_combo, self.kind_combo):
            combo.value_changed.connect(lambda _value: self._update_hints())
        self._update_hints()
        make_scrollable(self)
        self.mark_clean()
        self.name_edit.setFocus()

    def _update_hints(self) -> None:
        kind = self.kind_combo.value()
        self.kind_hint.setText(txt.gate_kind_hint(kind) if kind else "")
        placement = self.where_combo.value()
        stage_id = parse_placement(placement)[0] if placement else None
        missing = kind == "deliverable" and stage_id is not None and self.deliverable_counts.get(stage_id, 0) == 0
        self.deliverable_warning.setVisible(missing)
        if missing:
            self.deliverable_warning.setStyleSheet(f"color: {theme.current().warning}; font-weight: 600;")
            self.deliverable_warning.setText(t("wfd.gate_dialog.no_deliverables"))

    def perform_save(self) -> None:
        stage_id, applies_on = parse_placement(self.where_combo.value())
        values = {
            "kind": self.kind_combo.value(),
            "applies_on": applies_on,
            "description": self.description.toPlainText(),
            "allow_override": self.override.isChecked(),
            "approver_label": self.approver.text(),
        }
        if self.gate is None:
            self.gate_id = wd.add_gate(
                self.session, stage_id, self.name_edit.text(), position=self.position, **values
            )
        else:
            wd.update_gate(self.session, self.gate.id, name=self.name_edit.text(), **values)
            self.gate_id = self.gate.id
