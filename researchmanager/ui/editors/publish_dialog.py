"""``PublishDialog``: review a draft and publish it as a new immutable version.

Shows (1) the validation verdict - publishing is blocked while there are blocking problems, each listed in Hebrew -
(2) the comparison against the version it replaces (``diff_versions`` rendered by ``workflow_designer_text``), (3) what
publishing means for items that already run on an older version (they stay pinned to it until they are migrated
explicitly) and (4) an optional version note. ``publish_draft`` re-validates inside its own transaction, so a draft
that changed behind the dialog's back is still refused (its message appears inline).
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QTreeWidget,
    QTreeWidgetItem,
    QWidget,
)

from researchmanager.core import workflow_defs as wd
from researchmanager.core.workflow_defs_model import describe_version
from researchmanager.core.workspace import WorkspaceSession
from researchmanager.errors import ValidationError
from researchmanager.i18n import t
from researchmanager.ui import icons, theme
from researchmanager.ui.editors import workflow_designer_text as txt
from researchmanager.ui.editors.workflow_designer_fit import make_scrollable
from researchmanager.ui.widgets.forms import FormDialog

STATUS_ICONS = {"added": "circle-plus", "removed": "minus", "changed": "pencil"}
MAX_EXPANDED_TOP_LEVEL = 14  # beyond this many changed stages the tree opens collapsed


def _status_color(status: str) -> str:
    th = theme.current()
    return {"added": th.success, "removed": th.danger, "changed": th.info}.get(status, th.muted)


def fill_tree(tree: QTreeWidget, nodes: list[txt.DiffNode]) -> None:
    """Render ``DiffNode`` lines: an icon in the colour of the change AND the Hebrew words of the line."""

    def add(parent: QTreeWidget | QTreeWidgetItem, node: txt.DiffNode) -> None:
        item = QTreeWidgetItem(parent, [node.text])
        item.setToolTip(0, node.text)
        icon_name = STATUS_ICONS.get(node.status)
        if icon_name:
            item.setIcon(0, icons.icon(icon_name, size=16, color=_status_color(node.status)))
        for child in node.children:
            add(item, child)

    tree.clear()
    for node in nodes:
        add(tree, node)
    if len(nodes) <= MAX_EXPANDED_TOP_LEVEL:
        tree.expandAll()
    else:
        tree.expandToDepth(0)


class PublishDialog(FormDialog):
    """Publish the open draft of ``definition_id``. ``published_version_id`` is set after a successful save."""

    def __init__(self, session: WorkspaceSession, definition_id: int, *, parent: QWidget | None = None) -> None:
        super().__init__(t("wfd.publish.title"), parent=parent, save_text=t("wfd.publish.confirm"), min_width=720,
                         intro=t("wfd.publish.intro"))
        conn = session.conn
        self.session = session
        self.definition_id = definition_id
        self.published_version_id: int | None = None
        draft = wd.draft_version(conn, definition_id)
        if draft is None:
            raise ValidationError("wf_no_draft", id=definition_id)
        self.draft = draft
        info = wd.get_definition(conn, definition_id)
        self.description = describe_version(conn, draft.id)
        self.problems = wd.validate_draft(conn, draft.id)
        self.findings = txt.collect_findings(self.problems, self.description)
        self.previous = wd.latest_published(conn, definition_id)
        self._build_verdict()
        self._build_comparison(conn)
        self._build_pinning(info.instance_count)
        self.notes = self.add_row(t("wfd.publish.notes"), QPlainTextEdit(), hint=t("wfd.publish.notes_hint"))
        self.notes.setFixedHeight(64)
        self.notes.setPlainText(draft.notes or "")
        self.notes.setTabChangesFocus(True)
        if self.problems and self.save_button is not None:
            self.save_button.setEnabled(False)
            self.save_button.setToolTip(t("wfd.publish.blocked_tooltip"))
        make_scrollable(self)
        self.mark_clean()

    # ------------------------------------------------------------------ sections
    def _heading(self, key: str, **params: object) -> QLabel:
        label = QLabel(t(key, **params))
        label.setObjectName("subheading")
        return label

    def _build_verdict(self) -> None:
        th = theme.current()
        self.add_widget(self._heading("wfd.publish.verdict_heading"))
        row = QHBoxLayout()
        row.setSpacing(8)
        icon = QLabel()
        icon.setFixedSize(20, 20)
        self.verdict = QLabel()
        self.verdict.setWordWrap(True)
        errors = [f for f in self.findings if f.severity == txt.SEVERITY_ERROR]
        warnings = [f for f in self.findings if f.severity == txt.SEVERITY_WARNING]
        if errors:
            name, color, text = "alert-circle", th.danger, t("wfd.publish.blocked", count=len(errors))
        elif warnings:
            name, color, text = "alert-triangle", th.warning, t("wfd.publish.ready_warnings", count=len(warnings))
        else:
            name, color, text = "circle-check", th.success, t("wfd.publish.ready")
        icon.setPixmap(icons.icon(name, size=20, color=color).pixmap(20, 20))
        self.verdict.setText(text)
        self.verdict.setStyleSheet(f"color: {color}; font-weight: 600;")
        row.addWidget(icon)
        row.addWidget(self.verdict, 1)
        holder = QWidget()
        holder.setLayout(row)
        self.add_widget(holder)
        self.problem_list = QListWidget()
        self.problem_list.setAccessibleName(t("wfd.publish.problems_name"))
        self.problem_list.setMaximumHeight(110)
        self.problem_list.setTextElideMode(Qt.TextElideMode.ElideRight)
        for finding in self.findings:
            error = finding.severity == txt.SEVERITY_ERROR
            item = QListWidgetItem(
                icons.icon("alert-circle" if error else "alert-triangle", size=16,
                           color=th.danger if error else th.warning),
                finding.message,
            )
            item.setToolTip(finding.message)
            self.problem_list.addItem(item)
        self.problem_list.setVisible(bool(self.findings))
        self.add_widget(self.problem_list)

    def _build_comparison(self, conn) -> None:
        if self.previous is None:
            self.add_widget(self._heading("wfd.publish.compare_first"))
            note = QLabel(t("wfd.publish.first_version"))
            note.setObjectName("muted")
            note.setWordWrap(True)
            self.add_widget(note)
            self.tree = None
            self.diff = None
            return
        self.add_widget(self._heading("wfd.publish.compare_heading", number=self.previous.version_no))
        self.diff = wd.diff_versions(conn, self.previous.id, self.draft.id)
        summary = QLabel(txt.diff_summary(self.diff))
        summary.setObjectName("muted")
        summary.setWordWrap(True)
        self.add_widget(summary)
        names = txt.stage_names(describe_version(conn, self.previous.id), self.description)
        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        self.tree.setAccessibleName(t("wfd.publish.compare_name"))
        self.tree.setMinimumHeight(150)
        self.tree.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.tree.setUniformRowHeights(True)
        fill_tree(self.tree, txt.render_diff(self.diff, names))
        self.add_widget(self.tree)

    def _build_pinning(self, instance_count: int) -> None:
        text = t("wfd.publish.pinning")
        if instance_count:
            text = f"{text} {t('wfd.publish.pinning_count', count=instance_count)}"
        label = QLabel(text)
        label.setObjectName("muted")
        label.setWordWrap(True)
        self.pinning_label = label
        self.add_widget(label)

    # ------------------------------------------------------------------ saving
    def perform_save(self) -> None:
        self.published_version_id = wd.publish_draft(self.session, self.definition_id, notes=self.notes.toPlainText())
