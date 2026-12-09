"""Screen registrations for the shared widgets (merged into tests/screens.py)."""

from __future__ import annotations

from types import SimpleNamespace

from PySide6.QtWidgets import QLineEdit, QVBoxLayout, QWidget

from researchmanager.ui.widgets.empty_state import EmptyState
from researchmanager.ui.widgets.entity_table import Column, EntityTable, EntityView
from researchmanager.ui.widgets.forms import FormDialog
from researchmanager.ui.widgets.page_scaffold import PageScaffold, master_detail
from researchmanager.ui.widgets.pickers import ChoiceCombo, NullableDateEdit
from researchmanager.ui.widgets.search_box import SearchBox
from researchmanager.ui.widgets.swatches import ColorSwatchPicker, IconPicker

COLUMNS = [
    Column("name", "שם", stretch=True),
    Column("owner", "אחראי"),
    Column("due", "יעד", kind="date"),
    Column("pct", "התקדמות", kind="percent"),
]
ROWS = [
    {"id": 1, "name": "בדיקת עמידות חומר", "owner": "דנה כהן", "due": "2026-03-05", "pct": 40},
    {"id": 2, "name": "הזמנת ציוד מעבדה", "owner": "אבי לוי", "due": None, "pct": 100},
]


def _host(*widgets: QWidget) -> QWidget:
    host = QWidget()
    layout = QVBoxLayout(host)
    for widget in widgets:
        layout.addWidget(widget)
    return host


def entity_table(env):
    table = EntityTable(COLUMNS, accessible_name="טבלת דוגמה")
    table.set_rows(ROWS)
    return table


def entity_view(env):
    return EntityView(COLUMNS, empty_title="אין פריטים", empty_hint="הוסיפו פריט ראשון.", empty_action="פריט חדש")


def entity_view_filled(env):
    view = entity_view(env)
    view.set_rows(ROWS)
    view.apply_filter("לא קיים")
    return view


def empty_state(env):
    return EmptyState("אין פריטים", "הוסיפו פריט ראשון.", "פריט חדש")


def search_box(env):
    return _host(SearchBox())


def date_edit(env):
    edit = NullableDateEdit()
    edit.set_date_iso("2026-03-05")
    return _host(edit, NullableDateEdit())


def combo(env):
    box = ChoiceCombo(allow_none=True)
    box.set_items([("דנה כהן", 1), ("אבי לוי", 2)])
    return _host(box)


def swatches(env):
    color = ColorSwatchPicker()
    color.set_value("#18794e")
    icon = IconPicker()
    icon.set_value("flask")
    return _host(color, icon)


class _DemoForm(FormDialog):
    def __init__(self, read_only: bool = False) -> None:
        super().__init__("עריכת פריט", read_only=read_only, intro="מלאו את פרטי הפריט.")
        self.add_row("שם", QLineEdit("ניסוי"), required=True)
        self.add_row("הערה", QLineEdit(), hint="טקסט חופשי")
        self.add_row("תאריך יעד", NullableDateEdit())
        self.set_error("יש למלא את כל שדות החובה.")


def form_dialog(env):
    return _DemoForm()


def form_dialog_read_only(env):
    return _DemoForm(read_only=True)


def page_scaffold(env):
    page = PageScaffold("דף לדוגמה", SimpleNamespace(read_only=False), subtitle="כותרת משנה")
    page.add_button("פריט חדש", icon="plus", primary=True)
    page.add_button("עריכה", icon="pencil")
    page.add_toolbar_widget(SearchBox(), 1)
    page.add_stretch()
    master = EntityView(COLUMNS, empty_title="אין פריטים")
    master.set_rows(ROWS)
    detail = EmptyState("בחרו פריט להצגה")
    page.body.addWidget(master_detail(master, detail), 1)
    return page


SCREENS: dict[str, list] = {
    "EntityTable": [entity_table],
    "EntityView": [entity_view, entity_view_filled],
    "EmptyState": [empty_state],
    "SearchBox": [search_box],
    "NullableDateEdit": [date_edit],
    "ChoiceCombo": [combo],
    "ColorSwatchPicker": [swatches],
    "IconPicker": [swatches],
    "FormDialog": [form_dialog, form_dialog_read_only],
    "PageScaffold": [page_scaffold],
}
EXEMPT: set[str] = {"_Chooser"}  # base class of the two pickers, which are registered
MIN_SIZE: dict[str, tuple[int, int]] = {"PageScaffold": (960 - 220, 600 - 90)}
