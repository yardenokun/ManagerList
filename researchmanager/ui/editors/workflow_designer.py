"""``WorkflowDesigner``: the stage editor of a workflow definition (spec section 10, diagrams of section 15).

One widget, embedded by the page "סוגי משימות ותהליכים":

* the ordered list of stages (right) with add / duplicate / rename / remove / restore and move up / down,
* detail tabs of the selected stage (left): details, checklist steps, required fields, deliverables, gates, plus the
  transitions of the whole process and the flowchart preview,
* the live validation panel (click a problem to jump to the stage / transition it is about),
* the header with publish, discard draft, version history and template import / export.

Behaviour that matters
* **Only the draft is edited.** A published or retired version is shown read-only with a banner; the action "create a
  draft to edit" (``ensure_draft``) is explicit, so merely looking at a process never creates a draft.
* **Every change goes through the services** (``core.workflow_defs``, ``workflow_io``), which refuse a read-only
  session, run in one transaction and write the audit rows; the designer re-reads the version after each change, so
  it never holds a stale id (the selection is kept by the stable ``stage_key``).
* Errors are shown with ``dialogs.show_error`` (Hebrew message, technical details in the details pane); dialogs keep
  themselves open with the message inline.
* ``changed()`` fires after every change of the database through the designer, ``published(version_id)`` after a
  publish and ``imported(definition_id)`` after a template import (the designer then shows the new definition).
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QStackedLayout,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from researchmanager.core import workflow_defs as wd
from researchmanager.core import workflow_io
from researchmanager.core.workflow_defs_model import (
    DefinitionInfo,
    StageInfo,
    VersionDescription,
    VersionInfo,
    describe_version,
    get_version,
    list_versions,
)
from researchmanager.core.worktypes import field_type_label
from researchmanager.errors import RMError
from researchmanager.i18n import ltr, t
from researchmanager.ui import dialogs, icons, theme
from researchmanager.ui.editors import workflow_designer_ops as ops
from researchmanager.ui.editors import workflow_designer_text as txt
from researchmanager.ui.editors.gate_dialog import GateDialog
from researchmanager.ui.editors.publish_dialog import PublishDialog
from researchmanager.ui.editors.stage_dialog import RenameStageDialog, StageDialog
from researchmanager.ui.editors.transition_dialog import TransitionDialog
from researchmanager.ui.editors.workflow_designer_flow import FlowLayout
from researchmanager.ui.editors.workflow_designer_import import ImportDialog
from researchmanager.ui.editors.workflow_designer_items import DeliverableDialog, RequiredFieldsDialog, StepDialog
from researchmanager.ui.editors.workflow_designer_parts import (
    BUTTON_ICON,
    ItemPanel,
    PlaceholderStack,
    StageSummary,
    ValidationPanel,
    VersionHistoryDialog,
    gate_kind_icon,
    kind_icon,
    mark_icon,
)
from researchmanager.ui.widgets.empty_state import EmptyState
from researchmanager.ui.widgets.entity_table import Column, popup_menu
from researchmanager.ui.widgets.flowchart import FlowchartView
from researchmanager.ui.widgets.page_scaffold import master_detail
from researchmanager.ui.widgets.search_box import SearchBox

FILE_KIND = "workflow_template"
TEMPLATE_FILTER = "(*.yaml *.yml)"  # file patterns are not user-visible text
_INVALID_FILE_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_STACK_EMPTY, _STACK_MAIN = 0, 1
# Transitions table: the two stage columns share what is left, the rest is capped (long labels / gate names are cut
# and shown whole as a tooltip) so that "from" and "to" are never squeezed out of sight.
STAGE_COLUMN_MIN = 240  # narrowest usable stage list / detail pane (the page may give the designer under 700 px)
DETAIL_MIN = 340
TRANSITION_SECTION_MIN = 96
TRANSITION_KIND_WIDTH = 112
TRANSITION_LABEL_WIDTH = 112
TRANSITION_GATES_WIDTH = 124


def _safe_file_name(name: str) -> str:
    """A Windows-safe file name stem from a definition name (the name itself is never changed)."""
    cleaned = _INVALID_FILE_CHARS.sub(" ", name).strip(" .")
    return " ".join(cleaned.split())[:80] or t("wfd.export.fallback_name")


def split_sizes(total: int, handle: int = 0) -> list[int]:
    """Pane widths for the first display: a third for the stage list (never below its minimum), the rest for the
    details."""
    room = max(total - handle, 0)
    master = max(room // 3, min(STAGE_COLUMN_MIN, room))
    return [master, room - master]


class WorkflowDesigner(QWidget):
    """Stage editor, transitions, gates, deliverables, validation, publishing and template import / export."""

    changed = Signal()
    published = Signal(int)  # the id of the version that was just published
    imported = Signal(int)  # the id of the definition created from a template file (now shown)

    def __init__(self, controller, session, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.controller = controller
        self.session = session
        self._definition_id: int | None = None
        self._viewing: int | None = None  # an explicitly chosen version (history); None = draft, else latest
        self._info: DefinitionInfo | None = None
        self._desc: VersionDescription | None = None
        self._findings: list[txt.Finding] = []
        self._stage_key: str | None = None
        self._pending_stage_id: int | None = None
        self._refreshing = False
        self._banner_action = ""
        self._split_applied = False
        self._build()
        theme_signal = getattr(controller, "theme_changed", None)
        if theme_signal is not None:
            theme_signal.connect(self.refresh_theme)
        self._show_empty()

    # ================================================================================== construction
    def _build(self) -> None:
        self._stack = QStackedLayout(self)
        self._stack.setContentsMargins(0, 0, 0, 0)
        self.empty = EmptyState(t("wfd.empty.title"), t("wfd.empty.hint"), t("wfd.import.button"), icon_name="route")
        self.empty.action_clicked.connect(self.import_from_file)
        self._stack.addWidget(self.empty)
        main = QWidget()
        self._stack.addWidget(main)
        root = QVBoxLayout(main)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)
        root.addLayout(self._build_header())
        root.addWidget(self._build_banner())
        self.splitter = master_detail(self._build_stage_column(), self._build_detail(), master_share=1, detail_share=2)
        root.addWidget(self.splitter, 1)
        self.validation = ValidationPanel()
        self.validation.finding_activated.connect(self._on_finding)
        root.addWidget(self.validation)

    def _button(self, text: str, icon_name: str, callback: Callable[[], None], *, primary: bool = False,
                danger: bool = False) -> QPushButton:
        button = QPushButton(text)
        button.setIcon(icons.icon(icon_name, size=BUTTON_ICON, color=None if primary else None))
        if primary:
            button.setObjectName("primary")
        elif danger:
            button.setObjectName("danger")
        button.clicked.connect(lambda _checked=False: callback())
        return button

    def _build_header(self) -> QVBoxLayout:
        column = QVBoxLayout()
        column.setSpacing(8)
        title_row = QHBoxLayout()
        title_row.setSpacing(12)
        self.title_label = QLabel()
        self.title_label.setObjectName("subheading")
        self.title_label.setWordWrap(True)
        self.status_label = QLabel()
        self.counts_label = QLabel()
        self.counts_label.setObjectName("muted")
        title_row.addWidget(self.title_label, 1)
        title_row.addWidget(self.status_label)
        title_row.addWidget(self.counts_label)
        column.addLayout(title_row)
        bar_host = QWidget()
        bar = FlowLayout(bar_host, spacing=8)  # wraps at narrow widths instead of widening the whole designer
        self.publish_button = self._button(t("wfd.header.publish"), "circle-check", self.publish, primary=True)
        self.create_draft_button = self._button(t("wfd.header.create_draft"), "file-plus", self.create_draft,
                                                primary=True)
        self.discard_button = self._button(t("wfd.header.discard"), "trash", self.discard_draft, danger=True)
        self.history_button = self._button(t("wfd.header.history"), "versions", self.show_history)
        self.export_button = self._button(t("wfd.header.export"), "file-export", self.export_to_file)
        self.import_button = self._button(t("wfd.header.import"), "file-import", self.import_from_file)
        for button in (self.publish_button, self.create_draft_button, self.discard_button):
            bar.addWidget(button)
        bar.add_stretch()
        for button in (self.history_button, self.export_button, self.import_button):
            bar.addWidget(button)
        column.addWidget(bar_host)
        return column

    def _build_banner(self) -> QFrame:
        self.banner = QFrame()
        self.banner.setObjectName("banner")
        row = QHBoxLayout(self.banner)
        row.setContentsMargins(12, 8, 12, 8)
        row.setSpacing(12)
        self.banner_label = QLabel()
        self.banner_label.setWordWrap(True)
        self.banner_button = QPushButton()
        self.banner_button.clicked.connect(self._on_banner_action)
        row.addWidget(self.banner_label, 1)
        row.addWidget(self.banner_button)
        self.banner.setVisible(False)
        return self.banner

    # ------------------------------------------------------------------ stage column
    def _build_stage_column(self) -> QWidget:
        holder = QWidget()
        column = QVBoxLayout(holder)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(8)
        holder.setMinimumWidth(STAGE_COLUMN_MIN)
        title = QLabel(t("wfd.stages.title"))
        title.setObjectName("subheading")
        column.addWidget(title)
        self.search = SearchBox(t("wfd.stages.search"))
        self.search.setMinimumWidth(120)
        self.search.setAccessibleName(t("wfd.stages.search"))
        self.search.query_changed.connect(self._on_search)
        column.addWidget(self.search)
        columns = [
            Column("pos", t("wfd.stages.col_pos"), width=44),
            Column("name", t("wfd.stages.col_name"), stretch=True, decorate=self._decorate_stage_name),
            Column("marks", t("wfd.stages.col_marks"), decorate=self._decorate_marks),
        ]
        self.stage_panel = ItemPanel(
            columns, add_text=t("wfd.stages.add"), remove_text=t("wfd.stages.remove"),
            edit_text=t("wfd.stages.edit"), empty_title=t("wfd.stages.empty_title"),
            empty_hint=t("wfd.stages.empty_hint"), accessible_name=t("wfd.stages.list_name"), movable=True,
            compact=True, empty_icon="route",
        )
        self.duplicate_button = self.stage_panel.add_extra_button(t("wfd.stages.duplicate"), "copy-plus",
                                                                  self._duplicate_current)
        self.rename_button = self.stage_panel.add_extra_button(t("wfd.stages.rename"), "tag", self._rename_current)
        self.restore_button = self.stage_panel.add_extra_button(t("wfd.stages.restore"), "restore", None,
                                                                needs_selection=False)
        self.restore_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.restore_menu = QMenu(self.restore_button)
        self.restore_button.setMenu(self.restore_menu)
        self.stage_panel.add_requested.connect(self.add_stage)
        self.stage_panel.edit_requested.connect(self.edit_stage)
        self.stage_panel.remove_requested.connect(self.remove_stage)
        self.stage_panel.move_requested.connect(self.move_stage)
        self.stage_panel.current_id_changed.connect(self._on_stage_selected)
        self.stage_panel.context_requested.connect(self._on_stage_context)
        rename = QShortcut(QKeySequence("F2"), self.stage_panel)
        rename.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        rename.activated.connect(self._rename_current)
        column.addWidget(self.stage_panel, 1)
        return holder

    def _decorate_stage_name(self, row, item) -> None:
        stage: StageInfo = row["_stage"]
        tip = t("wfd.stages.key_tip", stage_key=ltr(stage.stage_key))
        issues = [f for f in self._findings if f.stage_key == stage.stage_key]
        if issues:
            error = any(f.severity == txt.SEVERITY_ERROR for f in issues)
            th = theme.current()
            item.setIcon(icons.icon("alert-circle" if error else "alert-triangle", size=16,
                                    color=th.danger if error else th.warning))
            tip = "\n".join([*(f.message for f in issues), tip])
        item.setToolTip(tip)

    @staticmethod
    def _decorate_marks(row, item) -> None:
        icon = mark_icon(row["_stage"])
        if icon is not None:
            item.setIcon(icon)

    # ------------------------------------------------------------------ detail tabs
    def _build_detail(self) -> QWidget:
        self.tabs = QTabWidget()
        self.tabs.setMinimumWidth(DETAIL_MIN)
        self.tabs.setAccessibleName(t("wfd.tabs.name"))
        self.summary = StageSummary()
        self.summary.edit_requested.connect(self._edit_current)
        self.summary.rename_requested.connect(self._rename_current)
        self._stage_stacks: list[PlaceholderStack] = []
        self._tab_index: dict[str, int] = {}
        self._add_tab(txt.TAB_GENERAL, t("wfd.tabs.general"), self._stage_stack(self.summary))
        self.steps_panel = ItemPanel(
            [Column("pos", t("wfd.steps.col_pos"), width=44), Column("name", t("wfd.steps.col_name"), stretch=True),
             Column("weight", t("wfd.steps.col_weight"), kind="number", width=90),
             Column("description", t("wfd.steps.col_description"), stretch=True)],
            add_text=t("wfd.steps.add"), empty_title=t("wfd.steps.empty_title"), empty_hint=t("wfd.steps.empty_hint"),
            accessible_name=t("wfd.steps.list_name"), movable=True, note=t("wfd.steps.note"), empty_icon="checklist",
        )
        self._add_tab(txt.TAB_STEPS, t("wfd.tabs.steps"), self._stage_stack(self.steps_panel))
        self.fields_panel = ItemPanel(
            [Column("label", t("wfd.fields.col_label"), stretch=True), Column("type", t("wfd.fields.col_type")),
             Column("work_type", t("wfd.fields.col_work_type"), stretch=True),
             Column("state", t("wfd.fields.col_state"))],
            add_text=t("wfd.fields.add"), remove_text=t("wfd.fields.remove"), empty_title=t("wfd.fields.empty_title"),
            empty_hint=t("wfd.fields.empty_hint"), accessible_name=t("wfd.fields.list_name"), empty_icon="list-details",
        )
        self.fields_panel.edit_button.setVisible(False)
        self._add_tab(txt.TAB_FIELDS, t("wfd.tabs.fields"), self._stage_stack(self.fields_panel))
        self.deliverables_panel = ItemPanel(
            [Column("pos", t("wfd.deliverables.col_pos"), width=44),
             Column("name", t("wfd.deliverables.col_name"), stretch=True),
             Column("required", t("wfd.deliverables.col_required"), kind="bool", width=80),
             Column("description", t("wfd.deliverables.col_description"), stretch=True)],
            add_text=t("wfd.deliverables.add"), empty_title=t("wfd.deliverables.empty_title"),
            empty_hint=t("wfd.deliverables.empty_hint"), accessible_name=t("wfd.deliverables.list_name"),
            movable=True, empty_icon="file",
        )
        self._add_tab(txt.TAB_DELIVERABLES, t("wfd.tabs.deliverables"), self._stage_stack(self.deliverables_panel))
        self.gates_panel = ItemPanel(
            [Column("pos", t("wfd.gates.col_pos"), width=44), Column("name", t("wfd.gates.col_name"), stretch=True),
             Column("kind", t("wfd.gates.col_kind"), decorate=lambda row, item: item.setIcon(gate_kind_icon(row["_kind"]))),
             Column("applies_on", t("wfd.gates.col_applies_on")),
             Column("approver", t("wfd.gates.col_approver"), width=120),
             Column("override", t("wfd.gates.col_override"))],
            add_text=t("wfd.gates.add"), empty_title=t("wfd.gates.empty_title"), empty_hint=t("wfd.gates.empty_hint"),
            accessible_name=t("wfd.gates.list_name"), movable=True, note=t("wfd.gates.note"), empty_icon="lock",
        )
        self._add_tab(txt.TAB_GATES, t("wfd.tabs.gates"), self._stage_stack(self.gates_panel))
        self.transitions_panel = ItemPanel(
            [Column("from", t("wfd.transitions.col_from"), stretch=True),
             Column("to", t("wfd.transitions.col_to"), stretch=True),
             Column("kind", t("wfd.transitions.col_kind"), width=TRANSITION_KIND_WIDTH,
                    decorate=lambda row, item: item.setIcon(kind_icon(row["_kind"]))),
             Column("label", t("wfd.transitions.col_label"), width=TRANSITION_LABEL_WIDTH),
             Column("reason", t("wfd.transitions.col_reason"), kind="bool", width=TRANSITION_SECTION_MIN),
             Column("gates", t("wfd.transitions.col_gates"), width=TRANSITION_GATES_WIDTH)],
            add_text=t("wfd.transitions.add"), empty_title=t("wfd.transitions.empty_title"),
            empty_hint=t("wfd.transitions.empty_hint"), accessible_name=t("wfd.transitions.list_name"),
            note=t("wfd.transitions.note"), empty_icon="git-branch", min_section=TRANSITION_SECTION_MIN,
        )
        self.focus_check = QCheckBox(t("wfd.transitions.focus"))
        self.focus_check.toggled.connect(lambda _checked: self._render_transitions())
        self.transitions_panel.add_toolbar_widget(self.focus_check)
        self._add_tab(txt.TAB_TRANSITIONS, t("wfd.tabs.transitions"), self.transitions_panel)
        self._add_tab(txt.TAB_DIAGRAM, t("wfd.tabs.diagram"), self._build_diagram_tab())
        for panel, ask in ((self.steps_panel, "step"), (self.deliverables_panel, "deliverable"),
                           (self.gates_panel, "gate")):
            panel.add_requested.connect(lambda kind=ask: self._add_item(kind))
            panel.edit_requested.connect(lambda row_id, kind=ask: self._edit_item(kind, row_id))
            panel.remove_requested.connect(lambda row_id, kind=ask: self._remove_item(kind, row_id))
            panel.move_requested.connect(lambda row_id, delta, kind=ask: self._move_item(kind, row_id, delta))
        self.fields_panel.add_requested.connect(self.choose_required_fields)
        self.fields_panel.remove_requested.connect(self._remove_required_field)
        self.transitions_panel.add_requested.connect(self.add_transition)
        self.transitions_panel.edit_requested.connect(self.edit_transition)
        self.transitions_panel.remove_requested.connect(self.remove_transition)
        self.transitions_panel.context_requested.connect(self._on_transition_context)
        return self.tabs

    def _add_tab(self, key: str, title: str, widget: QWidget) -> None:
        self._tab_index[key] = self.tabs.addTab(widget, title)

    def _stage_stack(self, content: QWidget) -> PlaceholderStack:
        stack = PlaceholderStack(content, t("wfd.stage_tabs.none_selected"), t("wfd.stage_tabs.none_hint"),
                                 icon_name="list-details")
        self._stage_stacks.append(stack)
        return stack

    def _build_diagram_tab(self) -> QWidget:
        holder = QWidget()
        column = QVBoxLayout(holder)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(8)
        bar = QHBoxLayout()
        bar.setSpacing(8)
        self.export_png_button = self._button(t("wfd.diagram.export_png"), "download", self.export_diagram_png)
        self.export_pdf_button = self._button(t("wfd.diagram.export_pdf"), "download", self.export_diagram_pdf)
        hint = QLabel(t("wfd.diagram.hint"))
        hint.setObjectName("muted")
        hint.setWordWrap(True)
        bar.addWidget(hint, 1)
        bar.addWidget(self.export_png_button)
        bar.addWidget(self.export_pdf_button)
        column.addLayout(bar)
        self.flowchart = FlowchartView()
        self.flowchart.node_clicked.connect(self.select_stage)
        column.addWidget(self.flowchart, 1)
        return holder

    # ================================================================================== public API
    def set_definition(self, definition_id: int | None, *, create_draft: bool = False) -> None:
        """Show a definition (``None`` clears the designer).

        The open draft is shown for editing; a definition without one shows its latest published version read-only
        with the "create a draft to edit" action. ``create_draft=True`` runs ``ensure_draft`` first (writable
        sessions only) for hosts that want the editable draft at once.
        """
        self._definition_id = definition_id
        self._viewing = None
        self._stage_key = None
        self._pending_stage_id = None
        self.search.clear()
        if definition_id is not None and create_draft and not self.session.read_only:
            try:
                wd.ensure_draft(self.session, definition_id)
            except RMError as error:
                dialogs.show_error(self, error)
        self.show_tab(txt.TAB_GENERAL)
        self.refresh()

    def definition_id(self) -> int | None:
        return self._definition_id

    def version_id(self) -> int | None:
        """The id of the version on show (the draft, or a published / retired version being viewed)."""
        return self._desc.version.id if self._desc else None

    def version_status(self) -> str | None:
        return self._desc.version.status if self._desc else None

    def description(self) -> VersionDescription | None:
        """The content on show, as read at the last refresh."""
        return self._desc

    def findings(self) -> list[txt.Finding]:
        return list(self._findings)

    def is_editable(self) -> bool:
        """True when edits are possible: a draft of a live definition in a writable session."""
        info, desc = self._info, self._desc
        return bool(
            desc is not None and info is not None and desc.version.status == "draft" and not info.archived
            and not self.session.read_only
        )

    def selected_stage_key(self) -> str | None:
        return self._stage_key

    def selected_stage(self) -> StageInfo | None:
        return self._stage()

    def select_stage(self, stage_key: str) -> bool:
        """Select a stage by its stable key (clearing a search that hides it). False when there is no such stage."""
        stage = self._desc.stage(stage_key) if self._desc else None
        if stage is None:
            return False
        if not self.stage_panel.select_id(stage.id):
            self.search.clear()
            self.search.flush()
            self.stage_panel.select_id(stage.id)
        return True

    def show_tab(self, tab: str) -> None:
        self.tabs.setCurrentIndex(self._tab_index[tab])

    def current_tab(self) -> str:
        index = self.tabs.currentIndex()
        return next(key for key, value in self._tab_index.items() if value == index)

    def refresh(self) -> None:
        """Re-read the shown version from the database and redraw everything (keeps the selected stage)."""
        if self._definition_id is None:
            self._show_empty()
            return
        conn = self.session.conn
        try:
            info = wd.get_definition(conn, self._definition_id)
        except RMError:  # the definition is gone: show the neutral state instead of a stale one
            self._definition_id = None
            self._show_empty()
            return
        version = self._pick_version(info)
        self._info = info
        self._desc = describe_version(conn, version.id) if version else None
        draft = self._desc is not None and self._desc.version.status == "draft"
        problems = wd.validate_draft(conn, version.id) if draft and version else []
        self._findings = txt.collect_findings(problems, self._desc) if draft and self._desc else []
        self._resolve_pending_selection()
        self._render()

    def showEvent(self, event) -> None:  # noqa: N802 - Qt override
        """The first time the designer is shown the stage list gets a third of the width (the splitter alone sizes
        its panes by their size hints, which favour the wide detail tabs); later the user's split is left alone."""
        super().showEvent(event)
        if not self._split_applied and self.splitter.width() > 0:
            self._split_applied = True
            self.splitter.setSizes(split_sizes(self.splitter.width(), self.splitter.handleWidth()))

    def refresh_theme(self) -> None:
        """Re-apply the colours that are set from the theme (chips, verdict, icons) after a theme switch."""
        self.validation.set_findings(self._findings, checked=self._checked())
        self.flowchart.refresh_theme()
        self._render_header()

    # ================================================================================== loading helpers
    def _pick_version(self, info: DefinitionInfo) -> VersionInfo | None:
        conn = self.session.conn
        if self._viewing is not None:
            try:
                version = get_version(conn, self._viewing)
            except RMError:
                version = None
            if version is not None and version.definition_id == info.id:
                return version
            self._viewing = None
        if info.draft_version_id is not None:
            return get_version(conn, info.draft_version_id)
        if info.published_version_id is not None:
            return get_version(conn, info.published_version_id)
        versions = list_versions(conn, info.id)
        return versions[-1] if versions else None

    def _resolve_pending_selection(self) -> None:
        desc = self._desc
        if desc is None:
            self._stage_key = None
            return
        if self._pending_stage_id is not None:
            stage = desc.stage_by_id(self._pending_stage_id)
            self._pending_stage_id = None
            if stage is not None:
                self._stage_key = stage.stage_key
        if self._stage_key is None or desc.stage(self._stage_key) is None:
            self._stage_key = desc.stages[0].stage_key if desc.stages else None

    def _stage(self) -> StageInfo | None:
        if self._desc is None or self._stage_key is None:
            return None
        return self._desc.stage(self._stage_key)

    def _checked(self) -> bool:
        return self._desc is not None and self._desc.version.status == "draft"

    def _lock_reason(self) -> str:
        if self.session.read_only:
            return t("widgets.read_only_tooltip")
        if self._info is not None and self._info.archived:
            return t("wfd.lock.archived")
        return t("wfd.lock.not_draft")

    # ================================================================================== rendering
    def _show_empty(self) -> None:
        self._info = None
        self._desc = None
        self._findings = []
        self._stack.setCurrentIndex(_STACK_EMPTY)
        self.empty.set_action_enabled(not self.session.read_only)

    def _render(self) -> None:
        self._stack.setCurrentIndex(_STACK_MAIN)
        self._render_header()
        self._render_banner()
        self._render_stage_list()
        self._render_stage_tabs()
        self._render_transitions()
        self._render_diagram()
        self.validation.set_findings(self._findings, checked=self._checked())
        self.validation.setVisible(self._desc is not None and self._checked())

    def _chip(self, kind: str) -> str:
        th = theme.current()
        color, background = {
            "draft": (th.accent, th.accent_soft),
            "published": (th.success, th.surface_alt),
            "retired": (th.muted, th.surface_alt),
        }.get(kind, (th.muted, th.surface_alt))
        return (f"color: {color}; background: {background}; border: 1px solid {color}; border-radius: 10px; "
                "padding: 2px 10px; font-weight: 600;")

    def _render_header(self) -> None:
        info, desc = self._info, self._desc
        if info is None:
            return
        self.title_label.setText(info.name)
        if desc is None:
            self.status_label.setText(t("wfd.header.no_version"))
            self.status_label.setStyleSheet(self._chip("retired"))
            self.counts_label.setText("")
        else:
            version = desc.version
            self.status_label.setText(
                t("wfd.header.version_status", number=version.version_no, status=txt.status_label(version.status))
            )
            self.status_label.setStyleSheet(self._chip(version.status))
            self.counts_label.setText(
                t("wfd.header.counts", stages=len(desc.stages), transitions=len(desc.transitions))
            )
        read_only = self.session.read_only
        draft_shown = desc is not None and desc.version.status == "draft"
        live = not info.archived
        has_draft = info.draft_version_id is not None
        self.publish_button.setVisible(draft_shown)
        self.discard_button.setVisible(draft_shown)
        self.create_draft_button.setVisible(not has_draft and live)
        self._guard(self.publish_button, draft_shown and live and not read_only, self._lock_reason())
        self._guard(self.discard_button, draft_shown and live and not read_only, self._lock_reason())
        self._guard(self.create_draft_button, not read_only, t("widgets.read_only_tooltip"))
        self.history_button.setEnabled(True)
        self.export_button.setEnabled(desc is not None)
        self._guard(self.import_button, not read_only, t("widgets.read_only_tooltip"))

    @staticmethod
    def _guard(widget: QWidget, enabled: bool, reason: str) -> None:
        widget.setEnabled(enabled)
        widget.setToolTip("" if enabled else reason)

    def _render_banner(self) -> None:
        info, desc = self._info, self._desc
        text, action, button = "", "", ""
        if info is None:
            pass
        elif info.archived:
            text = t("wfd.banner.archived")
        elif desc is None:
            text = t("wfd.banner.no_version")
            action, button = "create_draft", t("wfd.header.create_draft")
        elif desc.version.status != "draft":
            number, status = desc.version.version_no, txt.status_label(desc.version.status)
            if info.draft_version_id is not None:
                text = t("wfd.banner.viewing_old", number=number, status=status)
                action, button = "back", t("wfd.banner.back_to_draft")
            elif self._viewing is not None and desc.version.id != info.published_version_id:
                text = t("wfd.banner.viewing_old", number=number, status=status)
                action, button = "back", t("wfd.banner.back_to_current")
            else:
                text = t("wfd.banner.published", number=number)
                action, button = "create_draft", t("wfd.banner.create_draft")
        elif self.session.read_only:
            text = t("wfd.banner.read_only")
        if self.session.read_only and desc is not None and desc.version.status != "draft":
            text = f"{text} {t('wfd.banner.read_only_suffix')}"
        self._banner_action = action
        self.banner_label.setText(text)
        self.banner_button.setText(button)
        self.banner_button.setVisible(bool(action))
        if action == "create_draft":
            self.banner_button.setEnabled(not self.session.read_only)
            self.banner_button.setToolTip(t("widgets.read_only_tooltip") if self.session.read_only else "")
        else:
            self.banner_button.setEnabled(True)
            self.banner_button.setToolTip("")
        self.banner.setVisible(bool(text))

    def _render_stage_list(self) -> None:
        desc = self._desc
        rows = []
        if desc is not None:
            rows = [
                {"id": s.id, "pos": str(s.position), "name": s.name, "marks": txt.marks_text(s), "_stage": s}
                for s in desc.stages
            ]
        self._refreshing = True
        try:
            self.stage_panel.set_rows(rows)
            stage = self._stage()
            if stage is not None:
                self.stage_panel.select_id(stage.id)
            self._sync_restore_menu()
        finally:
            self._refreshing = False
        self.stage_panel.set_editable(self.is_editable(), self._lock_reason())
        self._on_search_state()

    def _sync_restore_menu(self) -> None:
        self.restore_menu.clear()
        candidates: list[StageInfo] = []
        if self.is_editable() and self._desc is not None:
            candidates = ops.removed_stages(self.session.conn, self._desc.version.id)
        for stage in candidates:
            action = self.restore_menu.addAction(stage.name)
            action.triggered.connect(lambda _checked=False, key=stage.stage_key: self.restore_stage(key))
        self.stage_panel.set_extra_available(self.restore_button, bool(candidates), t("wfd.stages.restore_none"))

    def _render_stage_tabs(self) -> None:
        stage = self._stage()
        editable, reason = self.is_editable(), self._lock_reason()
        has_stages = bool(self._desc and self._desc.stages)
        for stack in self._stage_stacks:
            stack.show_content(stage is not None)
            if stage is None:
                stack.set_placeholder(
                    t("wfd.stage_tabs.none_selected") if has_stages else t("wfd.stage_tabs.no_stages"),
                    t("wfd.stage_tabs.none_hint") if has_stages else t("wfd.stage_tabs.no_stages_hint"),
                )
        self.summary.set_stage(stage, editable=editable, reason=reason)
        for panel in (self.steps_panel, self.deliverables_panel, self.gates_panel, self.fields_panel):
            panel.set_editable(editable, reason)
        if stage is None:
            for panel in (self.steps_panel, self.deliverables_panel, self.gates_panel, self.fields_panel):
                panel.set_rows([])
            return
        self.steps_panel.set_rows(
            [{"id": s.id, "pos": str(s.position), "name": s.name, "weight": s.weight, "description": s.description or ""}
             for s in stage.step_templates]
        )
        self.deliverables_panel.set_rows(
            [{"id": d.id, "pos": str(d.position), "name": d.name, "required": d.required,
              "description": d.description or ""} for d in stage.deliverables]
        )
        self.gates_panel.set_rows(
            [{"id": g.id, "pos": str(g.position), "name": g.name, "kind": txt.gate_kind_label(g.kind), "_kind": g.kind,
              "applies_on": txt.applies_on_label(g.applies_on), "approver": g.approver_label or "",
              "override": t("wfd.gates.override_yes") if g.allow_override else t("wfd.gates.override_no")}
             for g in stage.gates]
        )
        self._render_fields(stage)

    def _render_fields(self, stage: StageInfo) -> None:
        conn = self.session.conn
        linked = ops.linked_work_types(conn, self._definition_id) if self._definition_id is not None else []
        self.fields_panel.set_rows(
            [{"id": f.field_id, "label": f.label, "type": field_type_label(f.data_type),
              "work_type": f.work_type_name,
              "state": t("wfd.fields.state_unavailable") if f.unavailable else t("wfd.fields.state_ok")}
             for f in stage.required_fields]
        )
        if linked:
            names = t("wfd.list_join").join(row["name"] for row in linked)
            self.fields_panel.note_label.setText(t("wfd.fields.note_linked", types=names))
        else:
            self.fields_panel.note_label.setText(t("wfd.fields.note_unlinked"))
        self.fields_panel.note_label.setVisible(True)
        self.fields_panel.set_add_allowed(bool(linked), t("wfd.fields.unlinked_tooltip"))

    def _render_transitions(self) -> None:
        desc = self._desc
        rows: list[dict[str, Any]] = []
        has_stages = bool(desc and desc.stages)
        if desc is not None:
            focus = self._stage_key if self.focus_check.isChecked() else None
            stages = {s.stage_key: s for s in desc.stages}
            for tr in desc.transitions:
                if focus is not None and focus not in (tr.from_key, tr.to_key):
                    continue
                source, target = stages[tr.from_key], stages[tr.to_key]
                rows.append(
                    {"id": tr.id, "from": source.name, "to": target.name,
                     "kind": txt.kind_label(tr.kind), "_kind": tr.kind, "label": tr.label or "",
                     "reason": tr.requires_reason,
                     "gates": t("wfd.list_join").join(g.name for g in txt.transition_gate_names(desc, tr))}
                )
        self.transitions_panel.set_rows(rows)
        self.transitions_panel.set_editable(self.is_editable(), self._lock_reason())
        self.transitions_panel.set_add_allowed(has_stages, t("wfd.transitions.no_stages_tooltip"))

    def _render_diagram(self) -> None:
        graph = txt.build_flow_graph(self._desc) if self._desc is not None else None
        if graph is not None:
            self.flowchart.set_graph(graph)
            self.flowchart.select_node(self._stage_key)
        has_nodes = graph is not None and bool(graph.nodes)
        self.export_png_button.setEnabled(has_nodes)
        self.export_pdf_button.setEnabled(has_nodes)

    # ================================================================================== selection / search
    def _on_stage_selected(self, stage_id: object) -> None:
        if self._refreshing:
            return
        stage = self._desc.stage_by_id(int(stage_id)) if (self._desc and stage_id is not None) else None
        key = stage.stage_key if stage else None
        if stage is None and self._stage_key is not None and self.stage_panel.view.table.visible_count() == 0:
            return  # everything is filtered out: keep the stage whose details are shown
        self._stage_key = key if stage is not None else self._stage_key
        self._render_stage_tabs()
        if self.focus_check.isChecked():
            self._render_transitions()
        self.flowchart.select_node(self._stage_key)

    def _on_search(self, text: str) -> None:
        self.stage_panel.view.apply_filter(text)
        self._on_search_state()

    def _on_search_state(self) -> None:
        self.stage_panel.set_move_blocked(t("wfd.stages.move_blocked") if self.search.text().strip() else "")

    def _on_finding(self, finding: txt.Finding) -> None:
        if self._desc is None:
            return
        target = txt.finding_target(finding, self._desc)
        if target.stage_key:
            self.select_stage(target.stage_key)
        self.show_tab(target.tab)
        if target.transition_id is not None:
            self.focus_check.setChecked(False)
            self.transitions_panel.select_id(target.transition_id)

    # ================================================================================== running changes
    def _apply(self, action: Callable[[], Any]) -> tuple[bool, Any]:
        """Run a service call. On success: redraw and announce. On refusal: show the Hebrew message, redraw."""
        try:
            result = action()
        except RMError as error:
            dialogs.show_error(self, error)
            self.refresh()
            return False, None
        self.refresh()
        self.changed.emit()
        return True, result

    def _after_dialog(self, dialog: QDialog, select_stage_id: int | None = None) -> bool:
        """Common tail of a dialog that saved by itself: select, redraw, announce. False when it was cancelled."""
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return False
        if select_stage_id is not None:
            self._pending_stage_id = select_stage_id
        self.refresh()
        self.changed.emit()
        return True

    def _version(self) -> int | None:
        return self._desc.version.id if self._desc else None

    def _confirm(self, key: str, **params: object) -> bool:
        return dialogs.confirm(self, t(key, **params), title=t("wfd.confirm.title"), yes=t("wfd.confirm.yes"),
                               no=t("common.cancel"))

    # ------------------------------------------------------------------ stages
    def add_stage(self) -> None:
        """Open the new-stage dialog (inserted after the selected stage, else at the end)."""
        if not self.is_editable() or self._desc is None:
            return
        stage = self._stage()
        position = stage.position + 1 if stage else None
        dialog = StageDialog(self.session, version_id=self._desc.version.id, position=position,
                             is_first=not self._desc.stages, parent=self)
        self._after_dialog(dialog, select_stage_id=None)
        if dialog.result() == QDialog.DialogCode.Accepted and dialog.stage_id is not None:
            self.select_stage_id(dialog.stage_id)

    def select_stage_id(self, stage_id: int) -> None:
        stage = self._desc.stage_by_id(stage_id) if self._desc else None
        if stage is not None:
            self.select_stage(stage.stage_key)

    def edit_stage(self, stage_id: int | None = None) -> None:
        stage = self._desc.stage_by_id(stage_id) if (self._desc and stage_id is not None) else self._stage()
        if stage is None or not self.is_editable() or self._desc is None:
            return
        dialog = StageDialog(self.session, version_id=self._desc.version.id, stage=stage, parent=self)
        self._after_dialog(dialog)

    def _edit_current(self) -> None:
        self.edit_stage()

    def _rename_current(self) -> None:
        stage = self._stage()
        if stage is None or not self.is_editable():
            return
        self._after_dialog(RenameStageDialog(self.session, stage, parent=self))

    def _duplicate_current(self) -> None:
        stage = self._stage()
        if stage is None or not self.is_editable():
            return
        ok, new_id = self._apply(lambda: ops.duplicate_stage(self.session, stage.id))
        if ok:
            self.select_stage_id(new_id)

    def remove_stage(self, stage_id: int | None = None) -> None:
        """Remove a stage from the draft (after confirmation) together with its transitions, gates, deliverables,
        steps and required fields. Earlier published versions keep it; it can be restored from them."""
        stage = self._desc.stage_by_id(stage_id) if (self._desc and stage_id is not None) else self._stage()
        if stage is None or not self.is_editable() or self._desc is None:
            return
        if not self._confirm("wfd.confirm.remove_stage", name=stage.name):
            return
        stages = self._desc.stages
        index = stages.index(stage)
        neighbour = stages[index + 1] if index + 1 < len(stages) else (stages[index - 1] if index > 0 else None)
        ok, _ = self._apply(lambda: wd.remove_stage(self.session, stage.id))
        if ok and neighbour is not None:
            self.select_stage(neighbour.stage_key)

    def restore_stage(self, stage_key: str) -> None:
        """Bring a removed stage back (same stable key, content and the transitions whose other end exists)."""
        if not self.is_editable() or self._desc is None:
            return
        version_id = self._desc.version.id
        ok, new_id = self._apply(lambda: ops.restore_stage(self.session, version_id, stage_key))
        if ok:
            self.select_stage_id(new_id)

    def move_stage(self, stage_id: int, delta: int) -> None:
        stage = self._desc.stage_by_id(stage_id) if self._desc else None
        if stage is None or not self.is_editable():
            return
        self._apply(lambda: wd.move_stage(self.session, stage.id, stage.position + delta))

    def stage_menu_entries(self, stage_id: int | None) -> list:
        """Entries of the stage context menu (label, callback, enabled) - ``None`` is a separator."""
        editable = self.is_editable()
        entries: list = [(t("wfd.stages.add"), self.add_stage, editable)]
        if stage_id is None or self._desc is None or self._desc.stage_by_id(stage_id) is None:
            return entries
        stage = self._desc.stage_by_id(stage_id)
        last = len(self._desc.stages)
        blocked = bool(self.search.text().strip())
        entries += [
            None,
            (t("wfd.stages.edit"), lambda: self.edit_stage(stage_id), editable),
            (t("wfd.stages.rename"), self._rename_current, editable),
            (t("wfd.stages.duplicate"), self._duplicate_current, editable),
            None,
            (t("wfd.panel.move_up"), lambda: self.move_stage(stage_id, -1), editable and stage.position > 1 and not blocked),
            (t("wfd.panel.move_down"), lambda: self.move_stage(stage_id, +1), editable and stage.position < last and not blocked),
            None,
            (t("wfd.stages.remove"), lambda: self.remove_stage(stage_id), editable),
        ]
        return entries

    def _on_stage_context(self, stage_id: object, position) -> None:
        popup_menu(self, position, self.stage_menu_entries(None if stage_id is None else int(stage_id)))

    # ------------------------------------------------------------------ steps / deliverables / gates
    def _item_stage(self) -> StageInfo | None:
        return self._stage() if self.is_editable() else None

    def _items_of(self, stage: StageInfo, kind: str):
        return {"step": stage.step_templates, "deliverable": stage.deliverables, "gate": stage.gates}[kind]

    def _gate_placements(self, stage: StageInfo) -> list[tuple[str, int, str]]:
        return [(txt.applies_on_label(where), stage.id, where) for where in ("exit", "entry")]

    def _deliverable_counts(self) -> dict[int, int]:
        return {s.id: len(s.deliverables) for s in (self._desc.stages if self._desc else ())}

    def _add_item(self, kind: str) -> None:
        stage = self._item_stage()
        if stage is None:
            return
        if kind == "step":
            dialog: QDialog = StepDialog(self.session, stage_id=stage.id, parent=self)
        elif kind == "deliverable":
            dialog = DeliverableDialog(self.session, stage_id=stage.id, parent=self)
        else:
            dialog = GateDialog(self.session, placements=self._gate_placements(stage),
                                deliverable_counts=self._deliverable_counts(), parent=self)
        if self._after_dialog(dialog):  # the new row is the selection, ready to be edited or moved
            panel, attribute = {"step": (self.steps_panel, "step_id"), "deliverable": (self.deliverables_panel,
                                "deliverable_id"), "gate": (self.gates_panel, "gate_id")}[kind]
            new_id = getattr(dialog, attribute)
            if new_id is not None:
                panel.select_id(new_id)

    def _edit_item(self, kind: str, row_id: int) -> None:
        stage = self._item_stage()
        item = next((i for i in self._items_of(stage, kind) if i.id == row_id), None) if stage else None
        if stage is None or item is None:
            return
        if kind == "step":
            dialog: QDialog = StepDialog(self.session, stage_id=stage.id, step=item, parent=self)
        elif kind == "deliverable":
            dialog = DeliverableDialog(self.session, stage_id=stage.id, deliverable=item, parent=self)
        else:
            dialog = GateDialog(self.session, placements=self._gate_placements(stage), gate=item,
                                deliverable_counts=self._deliverable_counts(), parent=self)
        self._after_dialog(dialog)

    def _remove_item(self, kind: str, row_id: int) -> None:
        stage = self._item_stage()
        item = next((i for i in self._items_of(stage, kind) if i.id == row_id), None) if stage else None
        if stage is None or item is None:
            return
        if not self._confirm(f"wfd.confirm.remove_{kind}", name=item.name):
            return
        service = {"step": wd.remove_step_template, "deliverable": wd.remove_deliverable, "gate": wd.remove_gate}[kind]
        self._apply(lambda: service(self.session, item.id))

    def _move_item(self, kind: str, row_id: int, delta: int) -> None:
        stage = self._item_stage()
        item = next((i for i in self._items_of(stage, kind) if i.id == row_id), None) if stage else None
        if stage is None or item is None:
            return
        service = {"step": wd.move_step_template, "deliverable": wd.move_deliverable, "gate": wd.move_gate}[kind]
        self._apply(lambda: service(self.session, item.id, item.position + delta))

    # ------------------------------------------------------------------ required fields
    def choose_required_fields(self) -> None:
        """Open the field picker of the selected stage (fields of the work types linked to this process)."""
        stage = self._item_stage()
        if stage is None or self._definition_id is None:
            return
        conn = self.session.conn
        options = ops.field_options(conn, self._definition_id, stage)
        linked = [row["name"] for row in ops.linked_work_types(conn, self._definition_id)]
        self._after_dialog(RequiredFieldsDialog(self.session, stage, options, linked_names=linked, parent=self))

    def _remove_required_field(self, field_id: int) -> None:
        stage = self._item_stage()
        info = next((f for f in stage.required_fields if f.field_id == field_id), None) if stage else None
        if stage is None or info is None:
            return
        if not self._confirm("wfd.confirm.remove_field", name=info.label):
            return
        self._apply(lambda: wd.remove_required_field(self.session, stage.id, field_id))

    # ------------------------------------------------------------------ transitions
    def add_transition(self, from_stage_id: int | None = None) -> None:
        if not self.is_editable() or self._desc is None or not self._desc.stages:
            return
        stage = self._stage()
        start = from_stage_id if from_stage_id is not None else (stage.id if stage else None)
        self._after_dialog(TransitionDialog(self.session, stages=self._desc.stages, from_stage_id=start, parent=self))

    def edit_transition(self, transition_id: int) -> None:
        tr = next((x for x in self._desc.transitions if x.id == transition_id), None) if self._desc else None
        if tr is None or not self.is_editable() or self._desc is None:
            return
        self._after_dialog(TransitionDialog(self.session, stages=self._desc.stages, transition=tr, parent=self))

    def remove_transition(self, transition_id: int) -> None:
        tr = next((x for x in self._desc.transitions if x.id == transition_id), None) if self._desc else None
        if tr is None or not self.is_editable() or self._desc is None:
            return
        source, target = self._desc.stage(tr.from_key), self._desc.stage(tr.to_key)
        if not self._confirm("wfd.confirm.remove_transition", source=source.name if source else tr.from_key,
                             target=target.name if target else tr.to_key):
            return
        self._apply(lambda: wd.remove_transition(self.session, tr.id))

    def add_gate_to_transition(self, transition_id: int) -> None:
        """A gate that guards this transition: on exit from its source or on entry to its target."""
        tr = next((x for x in self._desc.transitions if x.id == transition_id), None) if self._desc else None
        if tr is None or not self.is_editable() or self._desc is None:
            return
        source, target = self._desc.stage(tr.from_key), self._desc.stage(tr.to_key)
        if source is None or target is None:
            return
        placements = [
            (t("wfd.gates.place_exit", stage=source.name), source.id, "exit"),
            (t("wfd.gates.place_entry", stage=target.name), target.id, "entry"),
        ]
        self._after_dialog(
            GateDialog(self.session, placements=placements, deliverable_counts=self._deliverable_counts(), parent=self)
        )

    def transition_menu_entries(self, transition_id: int | None) -> list:
        editable = self.is_editable()
        entries: list = [(t("wfd.transitions.add"), self.add_transition, editable and bool(self._desc and self._desc.stages))]
        if transition_id is None:
            return entries
        entries += [
            None,
            (t("wfd.panel.edit"), lambda: self.edit_transition(transition_id), editable),
            (t("wfd.transitions.add_gate"), lambda: self.add_gate_to_transition(transition_id), editable),
            None,
            (t("wfd.panel.remove"), lambda: self.remove_transition(transition_id), editable),
        ]
        return entries

    def _on_transition_context(self, transition_id: object, position) -> None:
        popup_menu(self, position, self.transition_menu_entries(None if transition_id is None else int(transition_id)))

    # ================================================================================== versions
    def create_draft(self) -> None:
        """Open the draft (a clone of the latest published version, or an empty one) for editing."""
        if self._definition_id is None or self.session.read_only:
            return
        definition_id = self._definition_id
        ok, _ = self._apply(lambda: wd.ensure_draft(self.session, definition_id))
        if ok:
            self._viewing = None
            self.refresh()

    def discard_draft(self) -> None:
        """Delete the open draft (after confirmation); published versions are never touched."""
        if self._definition_id is None or not self.is_editable():
            return
        only_version = self._info is not None and self._info.version_count == 1
        key = "wfd.confirm.discard_only" if only_version else "wfd.confirm.discard"
        if not self._confirm(key):
            return
        definition_id = self._definition_id
        ok, _ = self._apply(lambda: wd.discard_draft(self.session, definition_id))
        if ok:
            self._viewing = None
            self._stage_key = None
            self.refresh()

    def publish(self) -> None:
        """Open the publish dialog (validation, comparison, version note) for the open draft."""
        if self._definition_id is None or not self.is_editable():
            return
        dialog = PublishDialog(self.session, self._definition_id, parent=self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        self._viewing = None
        self.refresh()
        self.changed.emit()
        if dialog.published_version_id is not None:
            self.published.emit(dialog.published_version_id)

    def show_history(self) -> None:
        """List every version (read-only) and open the chosen one for viewing."""
        if self._definition_id is None:
            return
        dialog = VersionHistoryDialog(self.session.conn, self._definition_id, shown_version_id=self.version_id(),
                                      parent=self)
        if dialog.exec() == QDialog.DialogCode.Accepted and dialog.chosen_version_id is not None:
            self.view_version(dialog.chosen_version_id)

    def view_version(self, version_id: int) -> None:
        """Show a version; the draft is editable, published / retired versions are read-only."""
        info = self._info
        if info is not None and version_id == info.draft_version_id:
            self._viewing = None
        else:
            self._viewing = version_id
        self.refresh()

    def _on_banner_action(self) -> None:
        if self._banner_action == "create_draft":
            self.create_draft()
        elif self._banner_action == "back":
            self._viewing = None
            self.refresh()

    # ================================================================================== files
    def export_to_file(self) -> None:
        """Export the version on show as a template file (validated YAML text, plain data only)."""
        if self._definition_id is None or self._desc is None or self._info is None:
            return
        name = _safe_file_name(self._info.name)
        default = t("wfd.export.default_name", name=name) + ".yaml"
        path = dialogs.pick_save_file(
            self, self.controller.settings, FILE_KIND, t("wfd.export.dialog_title"), default,
            f"{t('wfd.export.filter')} {TEMPLATE_FILTER}",
        )
        if not path:
            return
        if os.path.exists(path) and not dialogs.confirm(
            self, t("wfd.export.overwrite", path=ltr(path)), title=t("wfd.confirm.title"),
            yes=t("wfd.export.overwrite_yes"), no=t("common.cancel"),
        ):
            return
        try:
            data = workflow_io.export_definition(self.session.conn, self._definition_id, version_id=self._desc.version.id)
            workflow_io.write_template_file(path, data)
        except RMError as error:
            dialogs.show_error(self, error)
            return
        dialogs.info(self, t("wfd.export.done", path=ltr(path)), title=t("wfd.export.title"))

    def import_from_file(self) -> None:
        """Import a template file as a NEW definition (unpublished draft) and show it."""
        if self.session.read_only:
            return
        path = dialogs.pick_open_file(
            self, self.controller.settings, FILE_KIND, t("wfd.import.dialog_title"),
            f"{t('wfd.export.filter')} {TEMPLATE_FILTER}",
        )
        if not path:
            return
        try:
            data = workflow_io.read_template_file(path)
            summary = workflow_io.validate_template(data)
        except RMError as error:
            dialogs.show_error(self, error)
            return
        dialog = ImportDialog(self.session, data, summary, parent=self)
        if dialog.exec() != QDialog.DialogCode.Accepted or dialog.import_result is None:
            return
        result = dialog.import_result
        self.set_definition(result.definition_id)
        self.changed.emit()
        self.imported.emit(result.definition_id)
        if result.missing_fields:
            lines = [
                t("wfd.import.missing_line", stage=ltr(f.stage_key), work_type=f.work_type, field=ltr(f.field_key))
                for f in result.missing_fields
            ]
            dialogs.info(self, "\n".join([t("wfd.import.missing_head"), *lines]), title=t("wfd.import.title"))

    def _export_diagram(self, suffix: str, filter_key: str, writer: Callable[[str], Any]) -> None:
        if self._info is None or self._desc is None or not self._desc.stages:
            return
        default = t("wfd.diagram.default_name", name=_safe_file_name(self._info.name)) + suffix
        path = dialogs.pick_save_file(self, self.controller.settings, FILE_KIND, t("wfd.diagram.dialog_title"),
                                      default, f"{t(filter_key)} (*{suffix})")
        if not path:
            return
        if os.path.exists(path) and not dialogs.confirm(
            self, t("wfd.export.overwrite", path=ltr(path)), title=t("wfd.confirm.title"),
            yes=t("wfd.export.overwrite_yes"), no=t("common.cancel"),
        ):
            return
        try:
            writer(path)
        except RMError as error:
            dialogs.show_error(self, error)
            return
        dialogs.info(self, t("wfd.export.done", path=ltr(path)), title=t("wfd.export.title"))

    def export_diagram_png(self) -> None:
        self._export_diagram(".png", "wfd.diagram.filter_png", self.flowchart.export_png)

    def export_diagram_pdf(self) -> None:
        self._export_diagram(".pdf", "wfd.diagram.filter_pdf", self.flowchart.export_pdf)
