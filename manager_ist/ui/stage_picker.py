"""Stages and folders from a catalog in the UI: how a row of one looks (its English name and a "?" that explains it),
the explanation itself, and StagePicker, the dialog that adds them to a task.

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
    QTextBrowser,
    QToolButton,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from manager_ist import catalog
from manager_ist.ui.app import COLORS, icon

ROW_HEIGHT = 28  # list rows (steps, people): a comfortable click target
REF = Qt.ItemDataRole.UserRole + 1  # the catalog reference of a row ("" = a step typed by hand)
KIND = Qt.ItemDataRole.UserRole + 2  # "step", "folder", or HEADER: the title row of a group
NOTE = Qt.ItemDataRole.UserRole + 3  # a group title row: the quiet text after its title
CHEVRON = Qt.ItemDataRole.UserRole + 4  # a group title row that folds: the name of its arrow icon
HEADER = "header"
BADGE = 16  # the "?" circle
GAP = 8
MIN_ENGLISH = 40  # an English name that must be shortened to less than this is left out (the "?" stays)


# ------------------------------------------------------------------------------------------------ explanations


def explanation(ref: str) -> str:
    """What the "?" of a row shows: the entry, what is done in it, its documents and when to move on (a folder:
    what it keeps and when to open a task for it)."""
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
    return f"<div dir='rtl'>{head}{body}</div>"


def details(ref: str, full: bool) -> str:
    """The explanation of an entry as a page: in the card of the steps editor its documents and when to move on;
    `full` (the picker) also what is done and the advice of the guide that belongs to it."""
    item = catalog.entry(ref)
    if item is None:
        return ""
    muted, accent, soft = COLORS["muted"], COLORS["accent"], COLORS["accent_soft"]

    def caption(text: str) -> str:
        return f"<p style='color:{muted}; font-weight:600; margin-top:6px'>{text}</p>"

    if item.folder:
        parts = [caption("מה שומרים בה"), f"<p>{escape(item.does)}</p>"]
        parts += [caption("מתי פותחים משימה"), f"<p>{escape(item.advance)}</p>"]
    else:
        parts = [caption("מה מבצעים"), f"<p>{escape(item.does)}</p>"] if full else []
        # Qt does not mirror the columns of a table for right-to-left text: they are written from left to right,
        # so the abbreviation (the last cell) is at the start of the line and the names line up after it.
        rows = "".join(
            f"<tr><td align='right'>{escape(o.name)}"
            + (f" <span style='color:{muted}'>· {escape(o.note)}</span>" if o.note else "")
            + "</td><td width='48' align='center'"
            + (f" bgcolor='{soft}'><span style='color:{accent}; font-weight:600'>{escape(o.abbr)}</span>" if o.abbr else ">")
            + "</td></tr>"
            for o in item.outputs
        )
        parts += [caption("מסמכים ותוצרים"), f"<table width='100%' cellspacing='2' cellpadding='1'>{rows}</table>"]
        parts += [caption("מתי מתקדמים"), f"<p>{escape(item.advance)}</p>"]
    if full:
        title = f"<b style='font-size:11.5pt'>{escape(catalog.title(item))}</b>"
        parts = [f"<p>{title}&nbsp;&nbsp;<span style='color:{muted}'>{escape(item.english)}</span></p>", *parts]
        parts += [_tip(note) for note in catalog.notes(ref)]
    return f"<div dir='rtl'>{''.join(parts)}</div>"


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
    """Draws the rows of a list of steps: a row of a catalog entry ends with its English name and a "?" (hovering
    it explains the entry); a group title row shows its title in bold, a quiet note and, when it folds, an arrow."""

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index) -> None:
        if index.data(KIND) == HEADER:
            self._paint_header(painter, option, index)
            return
        item = catalog.entry(index.data(REF) or "")
        if item is None:
            super().paint(painter, option, index)
            return
        opt, english, badge = self._parts(option, index, item)
        _style(opt).drawControl(QStyle.ControlElement.CE_ItemViewItem, opt, painter, opt.widget)
        active = bool(option.state & (QStyle.StateFlag.State_Selected | QStyle.StateFlag.State_MouseOver))
        small = _small(opt.font)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setLayoutDirection(Qt.LayoutDirection.LeftToRight)  # the English name reads left to right
        if english.width() > 0:
            painter.setFont(small)
            painter.setPen(QColor(COLORS["muted"]))
            text = QFontMetrics(small).elidedText(item.english, Qt.TextElideMode.ElideRight, english.width())
            painter.drawText(english, Qt.AlignmentFlag.AlignCenter, text)
        painter.setPen(QPen(QColor(COLORS["accent" if active else "border"]), 1))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(QRectF(badge).adjusted(0.5, 0.5, -0.5, -0.5))
        small.setBold(True)
        painter.setFont(small)
        painter.setPen(QColor(COLORS["accent" if active else "disabled"]))
        painter.drawText(badge, Qt.AlignmentFlag.AlignCenter, "?")
        painter.restore()

    def helpEvent(self, event, view, option, index) -> bool:
        """Over the English name or the "?" of a catalog row: the explanation of the entry. Elsewhere: the row's
        own tooltip."""
        item = catalog.entry(index.data(REF) or "") if index.isValid() and index.data(KIND) != HEADER else None
        if item is not None and event.type() == QEvent.Type.ToolTip:
            _opt, english, badge = self._parts(option, index, item)
            zone = english.united(badge).adjusted(-4, 0, 4, 0)
            if zone.contains(event.pos()):
                QToolTip.showText(event.globalPos(), explanation(index.data(REF)), view.viewport(), zone)
                return True
        return super().helpEvent(event, view, option, index)

    def badge_rect(self, option: QStyleOptionViewItem, index) -> QRect:
        """Where the "?" of a catalog row is drawn (empty for other rows)."""
        item = catalog.entry(index.data(REF) or "")
        return self._parts(option, index, item)[2] if item is not None else QRect()

    def _parts(self, option: QStyleOptionViewItem, index, item: catalog.Entry) -> tuple[QStyleOptionViewItem, QRect, QRect]:
        """The row as drawn: its option, with the title shortened to leave room at the end, and the places of the
        English name (left out when there is little room) and of the "?"."""
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        room = _style(opt).subElementRect(QStyle.SubElement.SE_ItemViewItemText, opt, opt.widget).width()
        room -= BADGE + 2 * GAP  # what the title and the English name share
        wanted = QFontMetrics(_small(opt.font)).horizontalAdvance(item.english)
        space = room - opt.fontMetrics.horizontalAdvance(opt.text) - GAP
        english = wanted if wanted <= space else space if space >= MIN_ENGLISH else 0
        opt.text = opt.fontMetrics.elidedText(opt.text, Qt.TextElideMode.ElideRight, room - (english + GAP if english else 0))
        rect = option.rect  # laid out from left to right, then mirrored for a right-to-left list
        badge = QRect(rect.right() - GAP - BADGE + 1, rect.center().y() - BADGE // 2 + 1, BADGE, BADGE)
        name = QRect(badge.left() - GAP - english, rect.top(), english, rect.height())
        return opt, QStyle.visualRect(opt.direction, rect, name), QStyle.visualRect(opt.direction, rect, badge)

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
    """Ticks the stages and cross-cutting folders of a catalog to add to a task. What the task has already is
    shown ticked and cannot be changed; the rest starts as the guide suggests (every stage, no folder) when the
    task has nothing from the catalog yet, otherwise unticked."""

    def __init__(self, catalog_key: str, present: set[str], parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowFlags(  # minimize, maximize and close buttons, freely resizable (DESIGN section 7)
            Qt.WindowType.Window
            | Qt.WindowType.WindowTitleHint
            | Qt.WindowType.WindowSystemMenuHint
            | Qt.WindowType.WindowMinMaxButtonsHint
            | Qt.WindowType.WindowCloseButtonHint
        )
        self.catalog_key, self.present = catalog_key, set(present)
        offered = catalog.CATALOGS[catalog_key]
        self.setWindowTitle("בחירת שלבים ותיקיות")
        self.setMinimumSize(760, 560)
        self.resize(980, 720)

        heading = QLabel(f"בחירת שלבים ותיקיות · {offered.type_name}")
        heading.setObjectName("subheading")
        self.guide_button = QToolButton()
        self.guide_button.setText("?")
        self.guide_button.setStyleSheet(
            f"QToolButton {{ color: {COLORS['accent']}; border: 1px solid {COLORS['accent']}; border-radius: 10px;"
            " min-width: 18px; max-width: 18px; min-height: 18px; max-height: 18px; padding: 0; font-weight: 700; }"
        )  # the "?" of the rows, a little larger
        self.guide_button.setAccessibleName("הערות המדריך")
        general = [note for note in offered.notes if not note.codes]
        self.guide_button.setToolTip("<div dir='rtl'>" + "".join(_tip(note) for note in general) + "</div>")
        self.guide_button.clicked.connect(
            lambda: QToolTip.showText(self.guide_button.mapToGlobal(self.guide_button.rect().bottomLeft()),
                                      self.guide_button.toolTip(), self.guide_button)
        )  # fmt: skip
        intro = QLabel(
            "סמנו את מה שהמשימה צריכה. כל שלב שנבחר נהיה תת־משימה בלי תאריך יעד (תאריך יעד יש רק למשימה כולה). "
            "אפשר להוסיף עוד אחר כך."
        )
        intro.setObjectName("muted")
        intro.setWordWrap(True)
        quick = QHBoxLayout()
        quick.addWidget(QLabel("בחירה מהירה:"))
        self.preset_buttons = []
        for label, left_out in offered.presets:
            button = QPushButton(label)
            button.clicked.connect(lambda _checked=False, out=left_out: self.apply_preset(out))
            quick.addWidget(button)
            self.preset_buttons.append(button)

        self.list = QListWidget()
        self.list.setAccessibleName("שלבים ותיקיות לבחירה")
        self.list.setItemDelegate(EntryDelegate(self.list))
        fresh = not any(ref.startswith(f"{catalog_key}/") for ref in self.present)
        self.stage_header = header_item("שלבי הפרויקט")
        self.folder_header = header_item("תיקיות רוחביות")
        for folder, header in ((False, self.stage_header), (True, self.folder_header)):
            self.list.addItem(header)
            for entry in offered.entries:
                if entry.folder == folder:
                    self.list.addItem(self._row(entry, ticked=fresh and not folder))
        self.details = QTextBrowser()
        self.details.setAccessibleName("הסבר על השלב הנבחר")
        self.list.currentRowChanged.connect(self._show_details)
        self.list.itemChanged.connect(self._count)

        self.select_all_button = QPushButton("בחר הכול")
        self.select_all_button.clicked.connect(lambda: self._tick_all(True))
        self.clear_all_button = QPushButton("נקה הכול")
        self.clear_all_button.clicked.connect(lambda: self._tick_all(False))
        self.count_label = QLabel()
        self.count_label.setObjectName("muted")
        self.add_button = QPushButton("הוספה למשימה")
        self.add_button.setObjectName("primary")
        self.add_button.clicked.connect(self.accept)
        cancel = QPushButton("ביטול")
        cancel.clicked.connect(self.reject)

        top = QHBoxLayout()
        top.addWidget(heading)
        top.addWidget(self.guide_button)
        top.addStretch(1)
        top.addLayout(quick)
        body = QHBoxLayout()
        body.setSpacing(14)
        body.addWidget(self.list, 11)
        body.addWidget(self.details, 9)
        bottom = QHBoxLayout()
        for widget in (self.select_all_button, self.clear_all_button):
            bottom.addWidget(widget)
        bottom.addStretch(1)
        bottom.addWidget(self.count_label)
        bottom.addStretch(1)
        bottom.addWidget(self.add_button)
        bottom.addWidget(cancel)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(12)
        layout.addLayout(top)
        layout.addWidget(intro)
        layout.addLayout(body, 1)
        layout.addLayout(bottom)
        self._count()
        self.list.setCurrentRow(1)  # the first stage
        self.list.setFocus()

    def _row(self, entry: catalog.Entry, ticked: bool) -> QListWidgetItem:
        ref = catalog.reference(self.catalog_key, entry)
        item = QListWidgetItem(catalog.title(entry))
        item.setData(REF, ref)
        item.setData(KIND, "folder" if entry.folder else "step")
        item.setSizeHint(QSize(0, ROW_HEIGHT))
        if ref in self.present:  # already in the task: shown ticked, cannot be changed
            item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            item.setCheckState(Qt.CheckState.Checked)
            item.setToolTip("כבר במשימה")
            item.setForeground(QColor(COLORS["muted"]))
        else:
            item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if ticked else Qt.CheckState.Unchecked)
        return item

    def _rows(self) -> list[QListWidgetItem]:
        """The entries that may still be ticked or unticked."""
        rows = (self.list.item(row) for row in range(self.list.count()))
        return [item for item in rows if item.data(KIND) != HEADER and item.data(REF) not in self.present]

    def chosen(self) -> list[catalog.Entry]:
        """The ticked entries that the task does not have yet, in the order of the guide."""
        ticked = [item for item in self._rows() if item.checkState() == Qt.CheckState.Checked]
        return [catalog.entry(item.data(REF)) for item in ticked]

    def apply_preset(self, left_out: tuple[str, ...]) -> None:
        """A quick choice: every stage but the ones it leaves out (the folders stay as they are)."""
        for item in self._rows():
            entry = catalog.entry(item.data(REF))
            if not entry.folder:
                item.setCheckState(Qt.CheckState.Unchecked if entry.code in left_out else Qt.CheckState.Checked)

    def _tick_all(self, ticked: bool) -> None:
        for item in self._rows():
            item.setCheckState(Qt.CheckState.Checked if ticked else Qt.CheckState.Unchecked)

    def _count(self, *_) -> None:
        """The counts in the group titles and under the list; nothing new chosen = nothing to add."""
        rows = [self.list.item(row) for row in range(self.list.count())]
        entries = [item for item in rows if item.data(KIND) != HEADER]
        new = self.chosen()
        self.list.blockSignals(True)  # the titles are items too: changing them is not a change of the choice
        for folder, header, after in ((False, self.stage_header, ""), (True, self.folder_header, " · לא נספרות בהתקדמות")):
            mine = [item for item in entries if (item.data(KIND) == "folder") == folder]
            ticked = sum(item.checkState() == Qt.CheckState.Checked for item in mine)
            header.setData(NOTE, f"{ticked} מתוך {len(mine)} נבחרו{after}")
        self.list.blockSignals(False)
        steps = sum(not entry.folder for entry in new)
        self.count_label.setText(f"נבחרו להוספה: שלבים {steps}, תיקיות {len(new) - steps}")
        self.add_button.setEnabled(bool(new))

    def _show_details(self, row: int) -> None:
        item = self.list.item(row)
        ref = item.data(REF) if item is not None else None
        self.details.setHtml(details(ref, full=True) if ref else "")


def choose(parent: QWidget, catalog_key: str, present: set[str]) -> list[catalog.Entry]:
    """Opens the picker for `catalog_key`; the entries chosen to add (none when it was cancelled)."""
    dialog = StagePicker(catalog_key, present, parent)
    return dialog.chosen() if dialog.exec() == QDialog.DialogCode.Accepted else []
