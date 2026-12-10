"""``TransitionDialog``: create or edit an allowed move between two stages of a draft.

A transition has a kind (advance / skip / branch / rework / reopen), an optional label and a "reason required" flag.
The endpoints of an existing transition are fixed (the service changes only kind, label and the flag; to move an
endpoint remove the transition and add a new one). Rework loops are valid; the dialog says so, and says that the time
that passes never completes a stage.

The service accepts any combination of stages and judges the geometry (forward kinds forward, skip only over optional
stages, rework back, reopen only from a terminal stage) when the draft is validated. The dialog shows the same
verdict LIVE, with the same Hebrew sentences (``workflow_designer_text.transition_hints``), before anything is saved;
a refusal of the service itself (duplicate transition, a self-transition other than rework ...) appears inline.
"""

from __future__ import annotations

from collections.abc import Sequence

from PySide6.QtWidgets import QCheckBox, QLabel, QLineEdit, QWidget

from researchmanager.core import workflow_defs as wd
from researchmanager.core.workflow_defs_model import TRANSITION_KINDS, StageInfo, TransitionInfo
from researchmanager.core.workspace import WorkspaceSession
from researchmanager.i18n import t
from researchmanager.ui import theme
from researchmanager.ui.editors import workflow_designer_text as txt
from researchmanager.ui.editors.workflow_designer_fit import make_scrollable
from researchmanager.ui.widgets.forms import FormDialog
from researchmanager.ui.widgets.pickers import ChoiceCombo


class TransitionDialog(FormDialog):
    """Create (``transition=None``) or edit a transition. ``transition_id`` is set after a successful save."""

    def __init__(
        self,
        session: WorkspaceSession,
        *,
        stages: Sequence[StageInfo],
        transition: TransitionInfo | None = None,
        from_stage_id: int | None = None,
        to_stage_id: int | None = None,
        read_only: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        title = t("wfd.transition_dialog.edit_title") if transition else t("wfd.transition_dialog.new_title")
        super().__init__(title, parent=parent, read_only=read_only, min_width=560,
                         intro=t("wfd.transition_dialog.intro"))
        self.session = session
        self.stages = list(stages)
        self.transition = transition
        self.transition_id: int | None = transition.id if transition else None
        options = [(txt.stage_option_label(s), s.id) for s in self.stages]
        self.from_combo = ChoiceCombo()
        self.from_combo.set_items(options)
        self.from_combo.setAccessibleName(t("wfd.transition_dialog.from"))
        self.to_combo = ChoiceCombo()
        self.to_combo.set_items(options)
        self.to_combo.setAccessibleName(t("wfd.transition_dialog.to"))
        self.add_row(t("wfd.transition_dialog.from"), self.from_combo, required=True)
        self.add_row(t("wfd.transition_dialog.to"), self.to_combo, required=True)
        self.kind_combo = ChoiceCombo()
        self.kind_combo.set_items([(txt.kind_label(k), k) for k in TRANSITION_KINDS])
        self.kind_combo.setAccessibleName(t("wfd.transition_dialog.kind"))
        self.add_row(t("wfd.transition_dialog.kind"), self.kind_combo)
        self.kind_hint = QLabel()
        self.kind_hint.setObjectName("muted")
        self.kind_hint.setWordWrap(True)
        self.form.addRow("", self.kind_hint)
        self.label_edit = self.add_row(t("wfd.transition_dialog.label"), QLineEdit(),
                                       hint=t("wfd.transition_dialog.label_hint"))
        self.label_edit.setMaxLength(wd.NAME_MAX)
        self.reason = QCheckBox(t("wfd.transition_dialog.reason"))
        self.add_row(t("wfd.transition_dialog.reason_label"), self.reason, hint=t("wfd.transition_dialog.reason_hint"))
        self.geometry_hint = QLabel()
        self.geometry_hint.setWordWrap(True)
        self.geometry_hint.setVisible(False)
        self.body.addWidget(self.geometry_hint)
        self.loops_note = QLabel(t("wfd.transition_dialog.loops_note"))
        self.loops_note.setObjectName("muted")
        self.loops_note.setWordWrap(True)
        self.body.addWidget(self.loops_note)
        self.time_note = QLabel(t("wfd.transition_dialog.time_note"))
        self.time_note.setObjectName("muted")
        self.time_note.setWordWrap(True)
        self.body.addWidget(self.time_note)
        self._fill(from_stage_id, to_stage_id)
        for combo in (self.from_combo, self.to_combo, self.kind_combo):
            combo.value_changed.connect(lambda _value: self._update_hints())
        self._update_hints()
        make_scrollable(self)
        self.mark_clean()

    # ------------------------------------------------------------------ state
    def _fill(self, from_stage_id: int | None, to_stage_id: int | None) -> None:
        if self.transition is not None:
            tr = self.transition
            self.from_combo.set_value(tr.from_stage_id)
            self.to_combo.set_value(tr.to_stage_id)
            self.kind_combo.set_value(tr.kind)
            self.label_edit.setText(tr.label or "")
            self.reason.setChecked(tr.requires_reason)
            for combo in (self.from_combo, self.to_combo):
                combo.setEnabled(False)  # the service keeps the endpoints of a transition fixed
            note = QLabel(t("wfd.transition_dialog.endpoints_fixed"))
            note.setObjectName("muted")
            note.setWordWrap(True)
            self.body.insertWidget(0, note)
            return
        ids = [s.id for s in self.stages]
        start = from_stage_id if from_stage_id in ids else (ids[0] if ids else None)
        self.from_combo.set_value(start)
        if to_stage_id in ids:
            target = to_stage_id
        elif start in ids and ids.index(start) + 1 < len(ids):
            target = ids[ids.index(start) + 1]
        else:
            target = start
        self.to_combo.set_value(target)

    def current_problems(self) -> list[wd.Problem]:
        """What validating the draft would report about the transition as it is filled in right now."""
        from_id, to_id, kind = self.from_combo.value(), self.to_combo.value(), self.kind_combo.value()
        if from_id is None or to_id is None or kind is None:
            return []
        return txt.transition_hints(self.stages, from_id, to_id, kind)

    def _update_hints(self) -> None:
        kind = self.kind_combo.value()
        self.kind_hint.setText(txt.kind_hint(kind) if kind else "")
        lines = [p.message() for p in self.current_problems()]
        if self.from_combo.value() is not None and self.from_combo.value() == self.to_combo.value() and kind != "rework":
            lines.insert(0, t("error.wf_self_transition"))
        self.geometry_hint.setVisible(bool(lines))
        if lines:
            warning = theme.current().warning
            self.geometry_hint.setStyleSheet(f"color: {warning}; font-weight: 600;")
            self.geometry_hint.setText("\n".join([t("wfd.transition_dialog.warning_head"), *lines]))
        else:
            self.geometry_hint.setText("")

    # ------------------------------------------------------------------ saving
    def perform_save(self) -> None:
        kind = self.kind_combo.value()
        label = self.label_edit.text()
        if self.transition is None:
            self.transition_id = wd.add_transition(
                self.session, self.from_combo.value(), self.to_combo.value(), kind, label=label,
                requires_reason=self.reason.isChecked(),
            )
        else:
            wd.update_transition(
                self.session, self.transition.id, kind=kind, label=label, requires_reason=self.reason.isChecked()
            )
            self.transition_id = self.transition.id
