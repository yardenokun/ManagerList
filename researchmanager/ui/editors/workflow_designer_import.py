"""``ImportDialog``: confirm the import of a validated workflow template file.

The file was already read and validated (``workflow_io.read_template_file`` + ``validate_template``) by the time this
dialog opens, so everything it shows is what the importer will really create: a NEW definition with an unpublished
draft (nothing is executed, nothing is fetched). The user chooses the name, what happens when a live definition
already has it (the service's ``on_duplicate``: add a copy marker, or refuse) and whether a template that would not
pass publishing validation may still be imported as work in progress. A template the service refuses for validation
reasons keeps the dialog open and lists every problem in Hebrew.
"""

from __future__ import annotations

from collections.abc import Sequence

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QFormLayout,
    QFrame,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QVBoxLayout,
    QWidget,
)

from researchmanager.core import workflow_defs as wd
from researchmanager.core import workflow_io
from researchmanager.core.workspace import WorkspaceSession
from researchmanager.errors import ValidationError
from researchmanager.i18n import t
from researchmanager.ui import icons, theme
from researchmanager.ui.dialogs import StartLabel
from researchmanager.ui.editors import workflow_designer_text as txt
from researchmanager.ui.editors.workflow_designer_fit import make_scrollable
from researchmanager.ui.widgets.forms import FormDialog
from researchmanager.ui.widgets.pickers import ChoiceCombo

ON_DUPLICATE_CHOICES = ("suffix", "refuse")
STAGE_PREVIEW_ROWS = 5
DESCRIPTION_SHOWN = 300  # characters of the template's description shown in the preview


class ImportDialog(FormDialog):
    """Import ``data`` (a parsed, valid template).

    ``import_result`` is the service's ``ImportResult`` after saving (it is not called ``result``: that name belongs to
    ``QDialog.result()``, which callers and test helpers rely on).
    """

    def __init__(
        self,
        session: WorkspaceSession,
        data: object,
        summary: workflow_io.TemplateSummary,
        *,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(t("wfd.import.title"), parent=parent, save_text=t("wfd.import.confirm"), min_width=600,
                         intro=t("wfd.import.intro"))
        self.session = session
        self.data = data
        self.summary = summary
        self.import_result: workflow_io.ImportResult | None = None
        self._live_names = {wd.name_key(d.name) for d in wd.list_definitions(session.conn)}
        self.add_widget(self._summary_card())
        self.name_edit = self.add_row(t("wfd.import.name"), QLineEdit(summary.name), required=True)
        self.name_edit.setMaxLength(wd.NAME_MAX)
        self.duplicate_combo = ChoiceCombo()
        self.duplicate_combo.set_items(
            [(t(f"wfd.import.duplicate_{choice}"), choice) for choice in ON_DUPLICATE_CHOICES]
        )
        self.duplicate_combo.setAccessibleName(t("wfd.import.duplicate"))
        self.add_row(t("wfd.import.duplicate"), self.duplicate_combo, hint=t("wfd.import.duplicate_hint"))
        self.duplicate_warning = QLabel(t("wfd.import.name_taken"))
        self.duplicate_warning.setWordWrap(True)
        self.duplicate_warning.setStyleSheet(f"color: {theme.current().warning}; font-weight: 600;")
        self.body.addWidget(self.duplicate_warning)
        self.incomplete = QCheckBox(t("wfd.import.incomplete"))
        self.add_row(t("wfd.import.incomplete_label"), self.incomplete, hint=t("wfd.import.incomplete_hint"))
        self.problem_heading = QLabel(t("wfd.import.problems_heading"))
        self.problem_heading.setObjectName("subheading")
        self.problem_heading.setVisible(False)
        self.body.addWidget(self.problem_heading)
        self.problem_list = QListWidget()
        self.problem_list.setAccessibleName(t("wfd.import.problems_name"))
        self.problem_list.setMaximumHeight(130)
        self.problem_list.setVisible(False)
        self.body.addWidget(self.problem_list)
        self.name_edit.textChanged.connect(lambda _text: self._sync_warning())
        self._sync_warning()
        make_scrollable(self)
        self.mark_clean()

    # ------------------------------------------------------------------ preview
    def _summary_card(self) -> QWidget:
        card = QFrame()
        card.setObjectName("card")
        column = QVBoxLayout(card)
        column.setContentsMargins(14, 10, 14, 10)
        column.setSpacing(6)
        head = QLabel(t("wfd.import.checked"))
        head.setObjectName("subheading")
        column.addWidget(head)
        form = QFormLayout()
        form.setHorizontalSpacing(16)
        form.setVerticalSpacing(4)
        counts = (
            ("wfd.import.stages", len(self.summary.stage_names)),
            ("wfd.import.transitions", self.summary.transition_count),
            ("wfd.import.gates", self.summary.gate_count),
            ("wfd.import.deliverables", self.summary.deliverable_count),
            ("wfd.import.steps", self.summary.step_count),
        )
        self.count_labels: dict[str, StartLabel] = {}
        for key, number in counts:
            label = StartLabel(str(number))
            self.count_labels[key] = label
            form.addRow(t(key), label)
        column.addLayout(form)
        if self.summary.description:
            description = StartLabel(txt.short_text(self.summary.description, DESCRIPTION_SHOWN))
            description.setToolTip(self.summary.description)  # the whole text, for the person who wants to read it
            description.setWordWrap(True)
            column.addWidget(description)
        self.stage_list = QListWidget()
        self.stage_list.setAccessibleName(t("wfd.import.stage_list_name"))
        self.stage_list.setMaximumHeight(28 * STAGE_PREVIEW_ROWS)
        for name in self.summary.stage_names:
            self.stage_list.addItem(QListWidgetItem(name))
        self.stage_list.setSelectionMode(QListWidget.SelectionMode.NoSelection)
        column.addWidget(self.stage_list)
        return card

    def _sync_warning(self) -> None:
        taken = wd.name_key(self.name_edit.text()) in self._live_names and bool(self.name_edit.text().strip())
        self.duplicate_warning.setVisible(taken)

    # ------------------------------------------------------------------ problems
    def show_problems(self, problems: Sequence[wd.Problem]) -> None:
        """List every problem of the template (Hebrew); the dialog stays open."""
        self.problem_list.clear()
        color = theme.current().danger
        for problem in problems:
            item = QListWidgetItem(icons.icon("alert-circle", size=16, color=color), problem.message())
            item.setToolTip(problem.message())
            self.problem_list.addItem(item)
        self.problem_list.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.problem_heading.setVisible(bool(problems))
        self.problem_list.setVisible(bool(problems))

    # ------------------------------------------------------------------ saving
    def perform_save(self) -> None:
        try:
            self.import_result = workflow_io.import_definition(
                self.session,
                self.data,
                name=self.name_edit.text(),
                on_duplicate=self.duplicate_combo.value(),
                require_publishable=not self.incomplete.isChecked(),
            )
        except wd.DraftInvalidError as error:
            self.show_problems(error.problems)
            raise ValidationError("wfd_import_not_publishable", count=len(error.problems)) from error
