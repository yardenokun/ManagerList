"""WorkTypeDialog: create or edit a work type; ``duplicate_type_flow``: copy one under a new name.

A work type (spec section 10) carries a name, a description, the kinds of item it applies to (task / project /
subproject), a default category, a default progress mode, a colour and an icon. Its custom fields are edited with
``FieldsEditor`` / ``FieldDialog``; its workflow link belongs to the builder page.

The service decides what is valid and the dialog shows its message inline (``worktype_applies_none`` when no kind is
ticked, ``duplicate_name``, ``worktype_applies_in_use`` when a kind that records use is unticked ...). An archived
type and a read-only session open the dialog in view-only mode. A stored colour or icon the pickers do not offer
(for example written by a template import, or the seeded "timeline") is kept unless the user picks another one -
or explicitly picks "no icon", which does remove it.

The dialog opens with the cursor in the name; every input has an accessible name; the check boxes are tall enough to
hit (28 px); a keyboard user sees which icon or colour has the focus.
"""

from __future__ import annotations

from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from researchmanager.core import classification
from researchmanager.core import worktypes as wt
from researchmanager.core.constants import PROGRESS_MODES
from researchmanager.core.workspace import WorkspaceSession
from researchmanager.errors import RMError
from researchmanager.i18n import t
from researchmanager.ui import dialogs, theme
from researchmanager.ui.editors.dialog_layout import add_named_row, finish_dialog, name_input, plain_error_line
from researchmanager.ui.widgets.forms import FormDialog
from researchmanager.ui.widgets.metadata_inputs import ensure_hit_target, option_label
from researchmanager.ui.widgets.pickers import ChoiceCombo
from researchmanager.ui.widgets.swatches import ColorSwatchPicker, IconPicker

MIN_WIDTH = 580
PICKER_WIDTH = 270
APPLIES = (("applies_task", "task"), ("applies_project", "project"), ("applies_subproject", "subproject"))


def progress_mode_label(mode: str) -> str:
    """Hebrew name of a default progress mode."""
    return t("wtdlg.mode." + mode)


def progress_mode_hint(mode: str) -> str:
    """One-line Hebrew explanation of a default progress mode."""
    return t("wtdlg.mode_hint." + mode)


class WorkTypeDialog(FormDialog):
    """Create (``work_type_id=None``) or edit a work type. After ``accept`` the saved id is ``saved_id``."""

    def __init__(
        self, session: WorkspaceSession, *, work_type_id: int | None = None, parent: QWidget | None = None
    ) -> None:
        row = wt.get_work_type(session.conn, work_type_id) if work_type_id is not None else None
        archived = row is not None and row["archived_at"] is not None
        super().__init__(
            t("wtdlg.title_new") if row is None else t("wtdlg.title_edit"),
            parent=parent,
            read_only=session.read_only or archived,
            min_width=MIN_WIDTH,
            intro=t("wtdlg.archived_intro") if archived and not session.read_only else "",
        )
        plain_error_line(self)
        self.session = session
        self.work_type_id = work_type_id
        self.saved_id: int | None = None
        self._icon_touched = False
        self._stored_icon: str | None = row["icon"] if row is not None else None
        self._build()
        if row is not None:
            self._load(row)
        self._show_mode_hint()
        self._strengthen_focus_rings()
        self.mark_clean()
        finish_dialog(self, self.name_edit)

    # ------------------------------------------------------------------ construction
    def _build(self) -> None:
        self.name_edit = QLineEdit()
        add_named_row(self, t("wtdlg.name"), self.name_edit, required=True)
        self.description_edit = QPlainTextEdit()
        self.description_edit.setFixedHeight(72)
        self.description_edit.setTabChangesFocus(True)
        add_named_row(self, t("common.description"), self.description_edit)
        self._build_applies()
        self.category_combo = ChoiceCombo(allow_none=True, none_text=t("wtdlg.no_category"))
        self.category_combo.set_items(self._category_items(None))
        add_named_row(self, t("wtdlg.category"), self.category_combo)
        self._build_mode()
        self.color_picker = ColorSwatchPicker()
        self.add_row(t("wtdlg.color"), self._compact(self.color_picker))
        self.icon_picker = IconPicker()
        self.icon_note = QLabel(t("wtdlg.icon_kept"))
        self.icon_note.setObjectName("muted")
        self.icon_note.setWordWrap(True)
        self.icon_note.setVisible(False)
        # Clicking "no icon" while nothing is selected changes no value, so the picker says nothing: any click on
        # any of its buttons is a deliberate choice, whatever the value was.
        for button in self.icon_picker.findChildren(QToolButton):
            button.clicked.connect(self._icon_chosen)
        self.add_row(t("wtdlg.icon"), self._compact(self.icon_picker, self.icon_note))
        self.track(self.color_picker)
        self.track(self.icon_picker)

    def _icon_chosen(self) -> None:
        kept = self.icon_note.isVisibleTo(self)
        self._icon_touched = True
        self.icon_note.setVisible(False)
        if kept:  # dropping the stored icon is a change although the picker's own value did not move
            self._mark_dirty()

    @staticmethod
    def _compact(picker: QWidget, note: QLabel | None = None) -> QWidget:
        """The pickers are grids that would spread over the dialog's width: keep them a tidy block at the start."""
        picker.setMaximumWidth(PICKER_WIDTH)
        holder = QWidget()
        column = QVBoxLayout(holder)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(4)
        row = QHBoxLayout()
        row.addWidget(picker)
        row.addStretch(1)
        column.addLayout(row)
        if note is not None:
            column.addWidget(note)
        return holder

    def _strengthen_focus_rings(self) -> None:
        """Make the keyboard focus visible on the pickers. The theme's ``:checked`` border replaces its ``:focus``
        border, so the chosen icon looked the same with and without the focus, and a colour chip's own white ring
        vanishes on a light dialog. The pickers live in ``swatches.py`` (shared): the rules are added from here."""
        th = theme.current()
        self.icon_picker.setStyleSheet(
            f"QToolButton:focus {{ border: 2px solid {th.accent}; }}"
            f"QToolButton:checked:focus {{ border: 3px solid {th.accent}; }}"
        )
        for button in self.color_picker.findChildren(QToolButton):  # the chips carry a style sheet of their own
            button.setStyleSheet(button.styleSheet() + f"QToolButton:focus {{ border: 3px solid {th.text}; }}")

    def _build_applies(self) -> None:
        holder = QWidget()
        row = QHBoxLayout(holder)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(16)
        self.applies_boxes: dict[str, QCheckBox] = {}
        for column, kind in APPLIES:
            box = QCheckBox(t("worktype.entity." + kind))
            box.setChecked(kind == "task" and self.work_type_id is None)
            ensure_hit_target(box)
            self.applies_boxes[column] = box
            row.addWidget(box)
            self.track(box)
        row.addStretch(1)
        self.add_row(t("wtdlg.applies"), holder, hint=t("wtdlg.applies_hint"))

    def _build_mode(self) -> None:
        holder = QWidget()
        column = QVBoxLayout(holder)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(2)
        self.mode_combo = ChoiceCombo()
        self.mode_combo.set_items([(progress_mode_label(mode), mode) for mode in PROGRESS_MODES])
        self.mode_combo.value_changed.connect(lambda _value: self._show_mode_hint())
        column.addWidget(self.mode_combo)
        name_input(self.mode_combo, t("wtdlg.progress"))  # the row label belongs to the holder, not to the combo
        self.mode_hint = QLabel()
        self.mode_hint.setObjectName("muted")
        self.mode_hint.setWordWrap(True)
        column.addWidget(self.mode_hint)
        self.add_row(t("wtdlg.progress"), holder)
        self.track(self.mode_combo)

    def _show_mode_hint(self) -> None:
        self.mode_hint.setText(progress_mode_hint(str(self.mode_combo.value())))

    def _category_items(self, current: int | None) -> list[tuple[str, int]]:
        """Active categories, plus the stored default even if it was archived since (so saving keeps it)."""
        items = []
        for category in classification.list_categories(self.session.conn, include_archived=True):
            archived = category["archived_at"] is not None
            if not archived or category["id"] == current:
                items.append((option_label(category["name"], archived), category["id"]))
        return items

    def _load(self, row: object) -> None:
        self.name_edit.setText(row["name"])  # type: ignore[index]
        self.description_edit.setPlainText(row["description"] or "")  # type: ignore[index]
        for column, box in self.applies_boxes.items():
            box.setChecked(bool(row[column]))  # type: ignore[index]
        self.category_combo.set_items(self._category_items(row["default_category_id"]))  # type: ignore[index]
        self.category_combo.set_value(row["default_category_id"])  # type: ignore[index]
        self.mode_combo.set_value(row["default_progress_mode"])  # type: ignore[index]
        self.color_picker.set_value(row["color"])  # type: ignore[index]
        self.icon_picker.set_value(row["icon"])  # type: ignore[index]
        self._icon_touched = False
        self.icon_note.setVisible(row["icon"] is not None and self.icon_picker.value() is None)  # type: ignore[index]

    # ------------------------------------------------------------------ values
    def values(self) -> dict[str, object]:
        """The attributes as the service takes them."""
        icon = self.icon_picker.value()
        if icon is None and not self._icon_touched:  # the picker cannot show a stored icon it does not offer: keep it
            icon = self._stored_icon
        values: dict[str, object] = {
            "description": self.description_edit.toPlainText(),
            "color": self.color_picker.value(),
            "icon": icon,
            "default_category_id": self.category_combo.value(),
            "default_progress_mode": self.mode_combo.value(),
        }
        values.update({column: box.isChecked() for column, box in self.applies_boxes.items()})
        return values

    def perform_save(self) -> None:
        values = self.values()
        name = self.name_edit.text()
        if self.work_type_id is None:
            self.saved_id = wt.create_work_type(self.session, name, **values)  # type: ignore[arg-type]
        else:
            wt.update_work_type(self.session, self.work_type_id, name=name, **values)
            self.saved_id = self.work_type_id


# ======================================================================================================== duplicate


class TypeNameDialog(FormDialog):
    """Asks for the name of the copy of a work type, then duplicates it through the service."""

    def __init__(self, session: WorkspaceSession, source_id: int, parent: QWidget | None = None) -> None:
        source = wt.get_work_type(session.conn, source_id)
        super().__init__(
            t("wtdlg.title_duplicate"), parent=parent, save_text=t("wtdlg.duplicate_button"), min_width=520,
            intro=t("wtdlg.duplicate_intro"),
        )  # fmt: skip
        plain_error_line(self)
        self.session = session
        self.source_id = source_id
        self.saved_id: int | None = None
        # The service's own suggestion: "העתק של X", numbered when that name is taken, shortened to fit the limit.
        self.name_edit = QLineEdit(wt._copy_name(session.conn, source["name"]))
        add_named_row(self, t("wtdlg.duplicate_name"), self.name_edit, required=True)
        self.mark_clean()
        self.name_edit.setFocus()
        self.name_edit.selectAll()

    def perform_save(self) -> None:
        self.saved_id = wt.duplicate_work_type(self.session, self.source_id, name=self.name_edit.text())


def duplicate_type_flow(parent: QWidget | None, session: WorkspaceSession, work_type_id: int) -> int | None:
    """Ask for a name and copy the type (with its live fields and options). Returns the new type's id, or ``None``
    when the user cancelled or nothing could be done (the reason is shown)."""
    try:
        session.require_writable()
        dialog = TypeNameDialog(session, work_type_id, parent)
    except RMError as error:
        dialogs.show_error(parent, error)
        return None
    if dialog.exec() == QDialog.DialogCode.Accepted:
        return dialog.saved_id
    return None


def edit_type_flow(parent: QWidget | None, session: WorkspaceSession, work_type_id: int | None = None) -> int | None:
    """Open the create (``None``) or edit dialog; returns the saved type's id, or ``None`` when cancelled."""
    try:
        dialog = WorkTypeDialog(session, work_type_id=work_type_id, parent=parent)
    except RMError as error:
        dialogs.show_error(parent, error)
        return None
    if dialog.exec() == QDialog.DialogCode.Accepted:
        return dialog.saved_id
    return None
