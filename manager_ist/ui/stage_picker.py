"""Stages and folders from a catalog in the UI: how a row of one looks (its title and a "?" that explains it), the
explanation itself (the only place that shows the English name), and StagePicker, the dialog that decides which of them
a task has. TypeStepPicker does the same for the default steps of a task type that has no guide: the automatic ones
are ticked, the suggested ones are offered.

A row carries the catalog reference of its entry (REF); a row without one (a step typed by hand) is drawn as usual.
The explanations come from manager_ist.catalog at the moment they are shown, never from the workspace.
"""

from __future__ import annotations

from html import escape

from PySide6.QtCore import QEvent, QRect, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from manager_ist import catalog
from manager_ist.ui import widgets
from manager_ist.ui.app import COLORS, icon

ROW_HEIGHT = 28  # list rows (steps, people): a comfortable click target
REF = Qt.ItemDataRole.UserRole + 1  # the catalog reference of a row ("" = a step typed by hand)
KIND = Qt.ItemDataRole.UserRole + 2  # "step", "folder", or HEADER: the title row of a group
NOTE = Qt.ItemDataRole.UserRole + 3  # a group title row: the quiet text after its title
CHEVRON = Qt.ItemDataRole.UserRole + 4  # a group title row that folds: the name of its arrow icon
TYPE_ROW = Qt.ItemDataRole.UserRole + 5  # a row of a default step of a task type: its `Repo.type_step_rows` row
HEADER = "header"
BADGE = 16  # the "?" circle
GAP = 8


# ------------------------------------------------------------------------------------------------ explanations


def explanation(ref: str) -> str:
    """What the "?" of a row shows: the entry with its English name, what is done in it, its documents, when to move
    on (a folder: what it keeps and when to open a task for it) and the advice of the guide that belongs to it."""
    item = catalog.entry(ref)
    if item is None:
        return ""

    def part(caption: str, text: str) -> str:
        return f"<p><b>{caption}:</b> {escape(text)}</p>"

    head = f"<p><b>{escape(catalog.title(item))}</b><br><span style='color:{COLORS['muted']}'>{escape(item.english)}</span></p>"
    if item.folder:
        body = part("מה שומרים בה", item.does) + part("מתי פותחים משימה", item.advance)
    else:
        outputs = "<br>".join("• " + escape(f"{o.abbr} – {o.name}" if o.abbr else o.name) for o in item.outputs)
        body = part("מה מבצעים", item.does) + f"<p><b>מסמכים ותוצרים:</b><br>{outputs}</p>"
        body += part("מתי מתקדמים", item.advance)
    body += "".join(_tip(note) for note in catalog.notes(ref))
    return f"<div dir='rtl'>{head}{body}</div>"


def _tip(note: catalog.Note) -> str:
    return (
        f"<table width='100%' cellpadding='8' bgcolor='{COLORS['accent_soft']}' style='margin-top:10px'>"
        f"<tr><td><b>{escape(note.title)}</b><br>{escape(note.text)}</td></tr></table>"
    )


# ------------------------------------------------------------------------------------------------ rows


def _style(option: QStyleOptionViewItem) -> QStyle:
    return option.widget.style() if option.widget is not None else QApplication.style()


def _small(font: QFont) -> QFont:
    small = QFont(font)
    small.setPointSizeF(max(font.pointSizeF() - 1.5, 7))
    return small


class EntryDelegate(QStyledItemDelegate):
    """Draws the rows of a list of steps: a row of a catalog entry ends with a "?" (hovering it explains the entry);
    a group title row shows its title in bold, a quiet note and, when it folds, an arrow."""

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index) -> None:
        if index.data(KIND) == HEADER:
            self._paint_header(painter, option, index)
            return
        item = catalog.entry(index.data(REF) or "")
        if item is None:
            super().paint(painter, option, index)
            return
        opt, badge = self._parts(option, index)
        _style(opt).drawControl(QStyle.ControlElement.CE_ItemViewItem, opt, painter, opt.widget)
        active = bool(option.state & (QStyle.StateFlag.State_Selected | QStyle.StateFlag.State_MouseOver))
        small = _small(opt.font)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor(COLORS["accent" if active else "border"]), 1))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(QRectF(badge).adjusted(0.5, 0.5, -0.5, -0.5))
        small.setBold(True)
        painter.setFont(small)
        painter.setPen(QColor(COLORS["accent" if active else "disabled"]))
        painter.drawText(badge, Qt.AlignmentFlag.AlignCenter, "?")
        painter.restore()

    def helpEvent(self, event, view, option, index) -> bool:
        """Over the "?" of a catalog row: the explanation of the entry. Elsewhere: the row's own tooltip."""
        item = catalog.entry(index.data(REF) or "") if index.isValid() and index.data(KIND) != HEADER else None
        if item is not None and event.type() == QEvent.Type.ToolTip:
            zone = self._parts(option, index)[1].adjusted(-4, -4, 4, 4)
            if zone.contains(event.pos()):
                QToolTip.showText(event.globalPos(), explanation(index.data(REF)), view.viewport(), zone)
                return True
        return super().helpEvent(event, view, option, index)

    def badge_rect(self, option: QStyleOptionViewItem, index) -> QRect:
        """Where the "?" of a catalog row is drawn (empty for other rows)."""
        return self._parts(option, index)[1] if catalog.entry(index.data(REF) or "") is not None else QRect()

    def _parts(self, option: QStyleOptionViewItem, index) -> tuple[QStyleOptionViewItem, QRect]:
        """The row as drawn: its option, with the title shortened to leave room at the end, and the place of the
        "?"."""
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        room = _style(opt).subElementRect(QStyle.SubElement.SE_ItemViewItemText, opt, opt.widget).width()
        opt.text = opt.fontMetrics.elidedText(opt.text, Qt.TextElideMode.ElideRight, room - BADGE - 2 * GAP)
        rect = option.rect  # laid out from left to right, then mirrored for a right-to-left list
        badge = QRect(rect.right() - GAP - BADGE + 1, rect.center().y() - BADGE // 2 + 1, BADGE, BADGE)
        return opt, QStyle.visualRect(opt.direction, rect, badge)

    @staticmethod
    def _paint_header(painter: QPainter, option: QStyleOptionViewItem, index) -> None:
        bold = QFont(option.font)
        bold.setBold(True)
        small = _small(option.font)
        rect = option.rect
        x = rect.left() + GAP // 2  # from the start of the row, mirrored for a right-to-left list
        painter.save()
        chevron = index.data(CHEVRON)
        if chevron:
            box = QRect(x, rect.center().y() - 7, 14, 14)
            icon(chevron).paint(painter, QStyle.visualRect(option.direction, rect, box))
            x += 14 + GAP // 2
        for text, font, colour in ((index.data() or "", bold, "text"), (index.data(NOTE) or "", small, "muted")):
            width = QFontMetrics(font).horizontalAdvance(text) + 1
            place = QStyle.visualRect(option.direction, rect, QRect(x, rect.top(), width, rect.height()))
            painter.setFont(font)
            painter.setPen(QColor(COLORS[colour]))
            painter.drawText(place, Qt.AlignmentFlag.AlignCenter, text)
            x += width + GAP
        painter.restore()


def header_item(title: str) -> QListWidgetItem:
    """The title row of a group in a list of steps: it cannot be selected, ticked or renamed."""
    item = QListWidgetItem(title)
    item.setFlags(Qt.ItemFlag.ItemIsEnabled)
    item.setData(KIND, HEADER)
    item.setSizeHint(QSize(0, ROW_HEIGHT + 2))
    return item


# ------------------------------------------------------------------------------------------------ the picker


class StagePicker(QDialog):
    """Ticks the stages and cross-cutting folders of a catalog that a task should have. What the task has is ticked
    (unticking it takes it out of the task); a task with nothing from the catalog yet starts as the guide suggests:
    every stage, no folder. The "?" of a row explains it."""

    def __init__(self, catalog_key: str, present: set[str], parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowFlags(  # minimize, maximize and close buttons, freely resizable (DESIGN section 7)
            Qt.WindowType.Window
            | Qt.WindowType.WindowTitleHint
            | Qt.WindowType.WindowSystemMenuHint
            | Qt.WindowType.WindowMinMaxButtonsHint
            | Qt.WindowType.WindowCloseButtonHint
        )
        self.catalog_key = catalog_key
        offered = catalog.CATALOGS[catalog_key]
        self.setWindowTitle("התאמת שלבים")
        self.setMinimumSize(700, 540)
        self.resize(760, 720)

        heading = QLabel(f"התאמת שלבים · {offered.type_name}")
        heading.setObjectName("subheading")
        intro = QLabel("מה שמסומן נמצא במשימה. אפשר להוריד שלבים ולהוסיף תיקיות.")
        intro.setObjectName("muted")
        intro.setWordWrap(True)
        advice = " ".join(note.text for note in offered.notes if not note.codes)  # how to choose: on the quick choices
        quick = QHBoxLayout()
        quick_label = QLabel("בחירה מהירה:")
        quick_label.setToolTip(advice)
        quick.addWidget(quick_label)
        self.preset_buttons = []
        for label, left_out in offered.presets:
            button = QPushButton(label)
            button.setToolTip(advice)
            button.clicked.connect(lambda _checked=False, out=left_out: self.apply_preset(out))
            quick.addWidget(button)
            self.preset_buttons.append(button)

        self.list = QListWidget()
        self.list.setAccessibleName("שלבים ותיקיות של המשימה")
        self.list.setItemDelegate(EntryDelegate(self.list))
        fresh = not any(ref.startswith(f"{catalog_key}/") for ref in present)
        self.stage_header = header_item("שלבי הפרויקט")
        self.folder_header = header_item("תיקיות רוחביות")
        for folder, header in ((False, self.stage_header), (True, self.folder_header)):
            self.list.addItem(header)
            for entry in offered.entries:
                if entry.folder == folder:
                    ref = catalog.reference(catalog_key, entry)
                    self.list.addItem(self._row(entry, ref, ticked=ref in present or (fresh and not folder)))
        self.list.itemChanged.connect(self._count)

        self.count_label = QLabel()
        self.count_label.setObjectName("muted")
        self.ok_button = QPushButton("אישור")
        self.ok_button.setObjectName("primary")
        self.ok_button.clicked.connect(self.accept)
        cancel = QPushButton("ביטול")
        cancel.clicked.connect(self.reject)

        top = QHBoxLayout()
        top.addWidget(heading)
        top.addStretch(1)
        top.addLayout(quick)
        bottom = QHBoxLayout()
        bottom.addWidget(self.count_label)
        bottom.addStretch(1)
        bottom.addWidget(self.ok_button)
        bottom.addWidget(cancel)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(12)
        layout.addLayout(top)
        layout.addWidget(intro)
        layout.addWidget(self.list, 1)
        layout.addLayout(bottom)
        self._count()
        self.list.setCurrentRow(1)  # the first stage
        self.list.setFocus()
        widgets.fit_to_screen(self)

    @staticmethod
    def _row(entry: catalog.Entry, ref: str, ticked: bool) -> QListWidgetItem:
        item = QListWidgetItem(catalog.title(entry))
        item.setData(REF, ref)
        item.setData(KIND, "folder" if entry.folder else "step")
        item.setSizeHint(QSize(0, ROW_HEIGHT))
        item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsUserCheckable)
        item.setCheckState(Qt.CheckState.Checked if ticked else Qt.CheckState.Unchecked)
        return item

    def _rows(self) -> list[QListWidgetItem]:
        rows = (self.list.item(row) for row in range(self.list.count()))
        return [item for item in rows if item.data(KIND) != HEADER]

    def chosen(self) -> list[catalog.Entry]:
        """The ticked entries, in the order of the guide: what the task is to have."""
        return [catalog.entry(item.data(REF)) for item in self._rows() if item.checkState() == Qt.CheckState.Checked]

    def apply_preset(self, left_out: tuple[str, ...]) -> None:
        """A quick choice: every stage but the ones it leaves out (the folders stay as they are)."""
        for item in self._rows():
            entry = catalog.entry(item.data(REF))
            if not entry.folder:
                item.setCheckState(Qt.CheckState.Unchecked if entry.code in left_out else Qt.CheckState.Checked)

    def _count(self, *_) -> None:
        """The counts in the group titles and under the list."""
        rows = self._rows()
        self.list.blockSignals(True)  # the titles are items too: changing them is not a change of the choice
        for folder, header, after in ((False, self.stage_header, ""), (True, self.folder_header, " · לא נספרות בהתקדמות")):
            mine = [item for item in rows if (item.data(KIND) == "folder") == folder]
            ticked = sum(item.checkState() == Qt.CheckState.Checked for item in mine)
            header.setData(NOTE, f"{ticked} מתוך {len(mine)} נבחרו{after}")
        self.list.blockSignals(False)
        chosen = self.chosen()
        steps = sum(not entry.folder for entry in chosen)
        self.count_label.setText(f"במשימה: שלבים {steps}, תיקיות {len(chosen) - steps}")


def choose(parent: QWidget, catalog_key: str, present: set[str]) -> list[catalog.Entry] | None:
    """Opens the picker for `catalog_key`; the entries the task is to have, or None when it was cancelled."""
    dialog = StagePicker(catalog_key, present, parent)
    return dialog.chosen() if dialog.exec() == QDialog.DialogCode.Accepted else None


# ------------------------------------------------------------------------------------------------ default steps


class TypeStepPicker(QDialog):
    """Ticks the default steps of a task type (rows of `Repo.type_step_rows`) that a task should have. What the task
    has (`present`: ids of default steps) is ticked, and unticking it takes it out of the task; a task with none of
    them yet starts as the type says: the automatic steps ticked, the suggested ones not."""

    def __init__(self, offered: list[dict], present: set[int], parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowFlags(  # minimize, maximize and close buttons, freely resizable (DESIGN section 7)
            Qt.WindowType.Window
            | Qt.WindowType.WindowTitleHint
            | Qt.WindowType.WindowSystemMenuHint
            | Qt.WindowType.WindowMinMaxButtonsHint
            | Qt.WindowType.WindowCloseButtonHint
        )
        self.setWindowTitle("התאמת שלבים")
        self.setMinimumSize(560, 420)
        self.resize(640, 560)
        heading = QLabel("שלבי ברירת המחדל של סוג המשימה")
        heading.setObjectName("subheading")
        intro = QLabel("מה שמסומן נמצא במשימה. שלב אוטומטי נוסף לכל משימה חדשה מהסוג, ושלב מוצע נוסף רק אם מסמנים אותו.")
        intro.setObjectName("muted")
        intro.setWordWrap(True)
        self.list = QListWidget()
        self.list.setAccessibleName("שלבי ברירת המחדל של סוג המשימה")
        self.list.setItemDelegate(EntryDelegate(self.list))
        self._order = {row["id"]: number for number, row in enumerate(offered)}
        fresh = not any(row["id"] in present for row in offered)
        groups = (("auto", "שלבים אוטומטיים", "נוספים לכל משימה חדשה"), ("suggested", "שלבים מוצעים", "לפי הצורך"))
        for mode, title, note in groups:
            rows = [row for row in offered if row["mode"] == mode]
            if rows:
                header = header_item(title)
                header.setData(NOTE, note)
                self.list.addItem(header)
            for row in rows:
                self.list.addItem(self._row(row, ticked=row["id"] in present or (fresh and mode == "auto")))
        self.list.itemChanged.connect(self._count)
        self.count_label = QLabel()
        self.count_label.setObjectName("muted")
        ok_button = QPushButton("אישור")
        ok_button.setObjectName("primary")
        ok_button.clicked.connect(self.accept)
        cancel = QPushButton("ביטול")
        cancel.clicked.connect(self.reject)
        bottom = QHBoxLayout()
        bottom.addWidget(self.count_label)
        bottom.addStretch(1)
        bottom.addWidget(ok_button)
        bottom.addWidget(cancel)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(12)
        for part in (heading, intro):
            layout.addWidget(part)
        layout.addWidget(self.list, 1)
        layout.addLayout(bottom)
        self._count()
        self.list.setCurrentRow(1)
        self.list.setFocus()
        widgets.fit_to_screen(self)

    @staticmethod
    def _row(row: dict, ticked: bool) -> QListWidgetItem:
        item = QListWidgetItem(row["title"])
        item.setData(TYPE_ROW, row)
        item.setSizeHint(QSize(0, ROW_HEIGHT))
        item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsUserCheckable)
        item.setCheckState(Qt.CheckState.Checked if ticked else Qt.CheckState.Unchecked)
        extras = ([f'תיקייה: {widgets.ltr(row["folder_name"])}'] if row["folder_name"] else []) + (
            [f"פורמטים: {len(row['formats'])}"] if row["formats"] else []
        )
        item.setToolTip(" · ".join(extras))
        return item

    def chosen(self) -> list[dict]:
        """The ticked default steps, in the order of the type."""
        ticked = [item.data(TYPE_ROW) for item in self._rows() if item.checkState() == Qt.CheckState.Checked]
        return sorted(ticked, key=lambda row: self._order[row["id"]])

    def _rows(self) -> list[QListWidgetItem]:
        items = (self.list.item(number) for number in range(self.list.count()))
        return [item for item in items if item.data(KIND) != HEADER]

    def _count(self, *_) -> None:
        count = len(self.chosen())
        self.count_label.setText(
            "אין שלבים במשימה" if count == 0 else "שלב אחד במשימה" if count == 1 else f"במשימה: {count} שלבים"
        )


def choose_type_steps(parent: QWidget, offered: list[dict], present: set[int]) -> list[dict] | None:
    """Opens the picker for the default steps `offered`; the ones the task is to have, or None when it was cancelled."""
    dialog = TypeStepPicker(offered, present, parent)
    return dialog.chosen() if dialog.exec() == QDialog.DialogCode.Accepted else None
