"""DonutChart: geometry and hit-testing, percentages and tooltip texts, colours, legend, hover sync, empty state.

The widget is painted for real (grab) and pixels are compared with the slice colours, so the drawing and the
hit-testing are proven to agree.
"""

from __future__ import annotations

import math
from datetime import date

import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QColor, QEnterEvent, QFocusEvent, QHelpEvent, QImage, QKeyEvent, QMouseEvent
from PySide6.QtWidgets import QApplication, QLabel, QToolTip

from manager_ist import logic
from manager_ist.ui import donut
from manager_ist.ui.donut import (
    EMPTY_TEXT,
    GREY,
    PALETTE,
    DonutChart,
    ElidedLabel,
    count_text,
    one_line,
    percent_text,
    slice_at_angle,
    slice_colors,
    slice_edges,
    tooltip_text,
)


def make_slices(counts: list[int], labels: list[str] | None = None) -> list[logic.Slice]:
    total = sum(counts)
    names = labels or [f"קטגוריה {i + 1}" for i in range(len(counts))]
    return [logic.Slice(i + 1, name, c, 100.0 * c / total) for i, (name, c) in enumerate(zip(names, counts))]


@pytest.fixture
def chart(qtbot) -> DonutChart:
    widget = DonutChart()
    qtbot.addWidget(widget)
    widget.ring.resize(300, 300)
    return widget


def show(chart: DonutChart, counts: list[int], labels: list[str] | None = None) -> list[logic.Slice]:
    slices = make_slices(counts, labels)
    chart.set_slices(slices, sum(counts))
    return slices


def ring_point(chart: DonutChart, angle: float, radius: float | None = None) -> QPointF:
    """The point at `angle` (degrees clockwise from 12 o'clock) on the middle of the ring (or at `radius`)."""
    centre, outer, thickness = chart.ring.geometry_of_ring()
    r = outer - thickness / 2 if radius is None else radius
    return QPointF(
        centre.x() + r * math.sin(math.radians(angle)), centre.y() - r * math.cos(math.radians(angle))
    )


def middle_angles(counts: list[int]) -> list[float]:
    edges = slice_edges(counts)
    return [(start + end) / 2 for start, end in zip([0.0, *edges], edges)]


def pixels(chart: DonutChart) -> QImage:
    return chart.ring.grab().toImage()


def pixel(image: QImage, point: QPointF) -> QColor:
    return image.pixelColor(round(point.x()), round(point.y()))


# ------------------------------------------------------------------------------------------------ pure geometry


def test_slice_edges_end_exactly_at_360():
    assert slice_edges([3, 1]) == [270.0, 360.0]
    assert slice_edges([1] * 7)[-1] == 360.0
    assert slice_edges([5]) == [360.0]


@pytest.mark.parametrize(
    ("counts", "angle", "expected"),
    [
        ([3, 1], 0, 0),
        ([3, 1], 269.99, 0),
        ([3, 1], 270, 1),
        ([3, 1], 359.999, 1),
        ([3, 1], 360, 0),  # a full turn is the start again
        ([3, 1], -10, 1),  # negative angles wrap round
        ([5], 123, 0),
        ([2, 0, 2], 180, 2),  # an empty slice is never hit
        ([1] * 7, 359.9999999, 6),
        ([1] * 7, 0, 0),
    ],
)
def test_slice_at_angle(counts, angle, expected):
    assert slice_at_angle(counts, angle) == expected


@pytest.mark.parametrize("counts", [[], [0], [0, 0]])
def test_no_slice_without_tasks(counts):
    assert slice_at_angle(counts, 10) is None


# ------------------------------------------------------------------------------------------------ texts


def test_percentages_of_a_distribution_add_up_to_100():
    rows = [
        logic.TaskRow(id=i, title=f"משימה {i}", project_id=i % 13, project_name=f"פרויקט {i % 13}")
        for i in range(1, 200)
    ]
    rows += [logic.TaskRow(id=1000 + i, title="ללא פרויקט") for i in range(7)]
    slices = logic.distribution(rows, "project")
    assert len(slices) == 10  # nine projects and the merged tail
    assert sum(s.count for s in slices) == len(rows)
    assert sum(s.percent for s in slices) == pytest.approx(100.0)
    assert slices[-1].key == "others"


def test_count_text():
    assert count_text(1) == "משימה אחת"
    assert count_text(0) == "0 משימות"
    assert count_text(12) == "12 משימות"


@pytest.mark.parametrize(
    ("percent", "text"),
    [
        (100.0, "100%"),
        (50.0, "50%"),
        (33.333, "33.3%"),
        (12.5, "12.5%"),
        (0.0, "0%"),
        (0.04, "\N{LEFT-TO-RIGHT MARK}<0.1%"),
        (0.06, "0.1%"),
    ],
)
def test_percent_text(percent, text):
    assert percent_text(percent) == text


def test_the_tooltip_of_a_tiny_slice_keeps_its_parentheses_whatever_letter_the_label_starts_with():
    """The right-to-left marks of `ltr` once broke "Alpha: משימה אחת (<0.1%)" into "Alpha: <0.1%) משימה אחת (":
    a plain label takes its direction from its first strong letter, a Latin label is left to right."""
    text = tooltip_text(logic.Slice(3, "Alpha", 1, 0.03))
    assert text == "Alpha: משימה אחת (\N{LEFT-TO-RIGHT MARK}<0.1%)"
    assert "\N{RIGHT-TO-LEFT MARK}" not in text


def test_tooltip_text():
    assert tooltip_text(logic.Slice(3, "פרויקט אורון", 5, 37.5)) == "פרויקט אורון: 5 משימות (37.5%)"
    assert tooltip_text(logic.Slice(3, "פרויקט אורון", 1, 100.0)) == "פרויקט אורון: משימה אחת (100%)"


# ------------------------------------------------------------------------------------------------ colours


def test_palette_is_distinct_and_unassigned_and_others_are_grey():
    assert len(set(PALETTE)) == len(PALETTE) >= 10
    assert GREY not in PALETTE
    slices = [
        logic.Slice(1, "א", 9, 45.0),
        logic.Slice(None, "לא מוגדר", 6, 30.0),
        logic.Slice(2, "ב", 3, 15.0),
        logic.Slice("others", "אחרים", 2, 10.0),
    ]
    assert slice_colors(slices) == [PALETTE[0], GREY, PALETTE[1], GREY]


def test_ten_slices_get_ten_different_colours():
    colors = slice_colors(make_slices([10] * 10))
    assert len(set(colors)) == 10 and GREY not in colors


# ------------------------------------------------------------------------------------------------ hit-test and painting


def test_hit_test_by_angle_and_distance(chart):
    show(chart, [3, 1])
    ring = chart.ring
    assert ring.slice_at(ring_point(chart, 45)) == 0
    assert ring.slice_at(ring_point(chart, 269)) == 0
    assert ring.slice_at(ring_point(chart, 271)) == 1
    assert ring.slice_at(ring_point(chart, 330)) == 1
    centre, outer, thickness = ring.geometry_of_ring()
    assert ring.slice_at(centre) is None  # the hole
    assert ring.slice_at(ring_point(chart, 45, outer - thickness - 10)) is None
    assert ring.slice_at(ring_point(chart, 45, outer + 12)) is None  # outside the ring
    assert (
        ring.slice_at(ring_point(chart, 45, outer + 2)) == 0
    )  # the hovered ring is slightly thicker: small tolerance


def test_hit_test_follows_the_widget_size(chart):
    show(chart, [1, 1])
    chart.ring.resize(380, 240)  # not square: the ring is as big as the shorter side, in the middle
    centre, outer, _ = chart.ring.geometry_of_ring()
    assert (centre.x(), centre.y()) == (190, 120)
    assert outer == pytest.approx(120 - 5)
    assert chart.ring.slice_at(ring_point(chart, 90)) == 0
    assert chart.ring.slice_at(ring_point(chart, 270)) == 1


def test_painted_colours_match_the_slices_that_the_hit_test_finds(chart):
    counts = [40, 30, 20, 10]
    slices = show(chart, counts)
    image = pixels(chart)
    for i, angle in enumerate(middle_angles(counts)):
        point = ring_point(chart, angle)
        assert pixel(image, point) == QColor(chart.ring.colors[i])
        assert chart.ring.slice_at(point) == i
    assert chart.ring.colors == slice_colors(slices)


@pytest.mark.parametrize("counts", [[42], [30, 12], [20, 18, 16, 14, 12, 10, 8, 6, 4, 3]])
def test_one_two_and_ten_slices_are_drawn(chart, counts):
    show(chart, counts)
    image = pixels(chart)
    drawn = {pixel(image, ring_point(chart, a)).name() for a in middle_angles(counts)}
    assert drawn == {QColor(c).name() for c in chart.ring.colors}
    assert len(chart.rows) == len(counts)
    if len(counts) == 1:  # a single slice is a closed ring without a gap
        assert {pixel(image, ring_point(chart, a)).name() for a in range(0, 360, 15)} == {
            QColor(PALETTE[0]).name()
        }
    else:  # neighbouring slices are separated by a thin gap
        edge = pixel(image, ring_point(chart, slice_edges(counts)[0]))
        assert edge != QColor(chart.ring.colors[0]) and edge != QColor(chart.ring.colors[1])


def test_painting_at_double_resolution(chart):
    counts = [60, 40]
    show(chart, counts)
    image = QImage(600, 600, QImage.Format.Format_ARGB32)
    image.setDevicePixelRatio(2)
    image.fill(Qt.GlobalColor.white)
    chart.ring.render(image)
    for i, angle in enumerate(middle_angles(counts)):
        point = ring_point(chart, angle)
        assert image.pixelColor(round(point.x() * 2), round(point.y() * 2)) == QColor(chart.ring.colors[i])


def test_hovered_slice_is_drawn_thicker(chart):
    show(chart, [1, 1])
    resting = pixels(chart)  # the first grab lets the layout settle, so the ring is measured afterwards
    _, outer, _ = chart.ring.geometry_of_ring()
    just_outside = ring_point(chart, 45, outer + 2)
    before = pixel(resting, just_outside)
    chart.set_hover(0)
    hovered = pixels(chart)
    assert pixel(hovered, just_outside) == QColor(chart.ring.colors[0]) != before
    assert pixel(hovered, ring_point(chart, 225, outer + 2)) == before  # the other slice stays as it was


# ------------------------------------------------------------------------------------------------ tooltip and hover


def test_tooltip_text_at_a_point(chart):
    slices = show(chart, [3, 1], ["אלפא", "בטא"])
    assert chart.ring.tooltip_at(ring_point(chart, 45)) == "אלפא: 3 משימות (75%)" == tooltip_text(slices[0])
    assert chart.ring.tooltip_at(ring_point(chart, 300)) == "בטא: משימה אחת (25%)"
    assert chart.ring.tooltip_at(chart.ring.geometry_of_ring()[0]) == ""


def test_tooltip_is_shown_for_a_help_event(chart):
    show(chart, [3, 1], ["אלפא", "בטא"])
    point = ring_point(chart, 45).toPoint()
    event = QHelpEvent(QEvent.Type.ToolTip, point, chart.ring.mapToGlobal(point))
    QApplication.sendEvent(chart.ring, event)
    assert QToolTip.text() == "אלפא: 3 משימות (75%)"
    QToolTip.hideText()


def move_mouse(widget, point: QPoint) -> None:
    event = QMouseEvent(
        QEvent.Type.MouseMove, QPointF(point), QPointF(widget.mapToGlobal(point)),
        Qt.MouseButton.NoButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
    )  # fmt: skip
    QApplication.sendEvent(widget, event)


def test_mouse_over_the_ring_highlights_slice_and_legend_row(chart):
    show(chart, [3, 1])
    move_mouse(chart.ring, ring_point(chart, 300).toPoint())
    assert chart.hover == chart.ring.hover == 1
    assert [row.highlighted for row in chart.rows] == [False, True]
    move_mouse(chart.ring, ring_point(chart, 45).toPoint())
    assert chart.hover == 0 and [row.highlighted for row in chart.rows] == [True, False]
    move_mouse(chart.ring, chart.ring.geometry_of_ring()[0].toPoint())  # into the hole
    assert chart.hover is None and not any(row.highlighted for row in chart.rows)
    move_mouse(chart.ring, ring_point(chart, 300).toPoint())
    QApplication.sendEvent(chart.ring, QEvent(QEvent.Type.Leave))
    assert chart.hover is None and chart.ring.hover is None


def test_pointing_at_a_legend_row_highlights_its_slice(chart):
    show(chart, [3, 2, 1])
    centre = QPointF(5, 5)
    QApplication.sendEvent(chart.rows[1], QEnterEvent(centre, centre, centre))
    assert chart.hover == chart.ring.hover == 1
    assert [row.highlighted for row in chart.rows] == [False, True, False]
    QApplication.sendEvent(chart.rows[1], QEvent(QEvent.Type.Leave))
    assert chart.hover is None and chart.ring.hover is None


def test_keyboard_focus_on_a_legend_row_highlights_its_slice(chart):
    show(chart, [3, 2, 1])
    QApplication.sendEvent(chart.rows[2], QFocusEvent(QEvent.Type.FocusIn, Qt.FocusReason.TabFocusReason))
    assert chart.hover == chart.ring.hover == 2
    QApplication.sendEvent(chart.rows[2], QFocusEvent(QEvent.Type.FocusOut, Qt.FocusReason.TabFocusReason))
    assert chart.hover is None


def test_new_slices_clear_the_highlight(chart):
    show(chart, [3, 2, 1])
    chart.set_hover(1)
    show(chart, [5, 5])
    assert chart.hover is None and chart.ring.hover is None


# ------------------------------------------------------------------------------------------------ legend


def test_legend_rows_show_label_count_and_percent_and_are_accessible(chart):
    slices = show(chart, [3, 1], ["אלפא", "בטא"])
    assert len(chart.rows) == 2
    for row, piece in zip(chart.rows, slices):
        assert row.focusPolicy() != Qt.FocusPolicy.NoFocus
        assert row.accessibleName() == row.toolTip() == tooltip_text(piece)
        texts = {QLabel.text(label) for label in row.findChildren(QLabel)}
        assert {piece.label, str(piece.count), percent_text(piece.percent)} <= texts
    assert chart.ring.accessibleName() == "תרשים התפלגות"
    assert "אלפא: 3 משימות (75%)" in chart.ring.accessibleDescription()


def test_legend_rows_can_be_reached_with_the_keyboard(chart, qtbot):
    show(chart, [3, 2, 1])
    chart.resize(640, 320)
    chart.show()
    qtbot.waitExposed(chart)
    chart.activateWindow()
    chart.rows[0].setFocus()
    qtbot.waitUntil(lambda: chart.rows[0].hasFocus())
    assert chart.hover == 0
    chart.rows[0].focusNextPrevChild(True)
    assert chart.rows[1].hasFocus() and chart.hover == 1


def test_setting_slices_twice_leaves_one_set_of_rows(chart):
    show(chart, [3, 2, 1])
    show(chart, [4, 4])
    assert len(chart.rows) == 2
    assert len(chart.findChildren(donut._Row)) == 2


def test_long_hebrew_label_is_elided_and_the_tooltip_has_it_all(chart, qtbot):
    long_label = "הצוות לפיתוח מערכות מדידה אופטיות מתקדמות ולניסויים בתנאי שדה קיצוניים " * 2
    show(chart, [3, 1], [long_label, "קצר"])
    chart.resize(640, 320)
    chart.show()
    qtbot.waitExposed(chart)
    label = chart.rows[0].findChildren(ElidedLabel)[0]
    qtbot.waitUntil(lambda: "…" in QLabel.text(label))
    assert label.text() == long_label  # the full text is kept
    assert len(QLabel.text(label)) < len(long_label)
    assert long_label in chart.rows[0].toolTip()
    short = chart.rows[1].findChildren(ElidedLabel)[0]
    assert QLabel.text(short) == "קצר" and short.toolTip() == ""


def test_elided_label_shows_everything_when_there_is_room(qtbot):
    label = ElidedLabel("דנה אלון")
    qtbot.addWidget(label)
    label.resize(300, 24)
    label.show()
    qtbot.waitExposed(label)
    assert QLabel.text(label) == "דנה אלון" and label.toolTip() == ""
    label.resize(30, 24)
    qtbot.waitUntil(lambda: "…" in QLabel.text(label))
    assert label.toolTip() == "דנה אלון"
    label.setText("שם אחר")
    assert label.text() == "שם אחר"


def test_one_line_text_has_no_line_breaks_and_no_dangling_bidi_controls():
    assert one_line("שורה ראשונה\nשורה שנייה\r\nשלישית\u2028רביעית") == "שורה ראשונה שורה שנייה שלישית רביעית"
    assert one_line("  כותרת\tעם   רווחים  ") == "כותרת עם רווחים"
    assert one_line("\u202eדנה אלון\u202c") == "דנה אלון"  # an override could reverse the rest of the line
    assert one_line("\u2067שם\u2069 ושם") == "שם ושם"
    assert one_line("\u200fשלום\u200e") == "\u200fשלום\u200e"  # plain direction marks are harmless: kept
    assert one_line("") == ""


def test_elided_label_shows_markup_and_line_breaks_as_typed_text(qtbot):
    label = ElidedLabel()
    qtbot.addWidget(label)
    label.resize(400, 24)
    label.setText("<b>חשוב</b>\nלבדוק")
    assert label.textFormat() == Qt.TextFormat.PlainText
    assert QLabel.text(label) == "<b>חשוב</b> לבדוק"
    assert label.text() == "<b>חשוב</b>\nלבדוק"  # the full text is what was given


# ------------------------------------------------------------------------------------------------ empty state


def test_empty_state(chart):
    show(chart, [3, 1])
    chart.set_slices([], 0)
    assert EMPTY_TEXT == "אין משימות התואמות את המסננים"
    assert chart.rows == [] and chart.ring.slices == []
    assert chart.ring.accessibleDescription() == EMPTY_TEXT
    assert (
        chart.ring.slice_at(ring_point(chart, 45)) is None
        and chart.ring.tooltip_at(ring_point(chart, 45)) == ""
    )
    # a grey ring is drawn instead of the slices
    assert pixel(pixels(chart), ring_point(chart, 45)) == QColor(donut.COLORS["border"])
    assert not chart.findChildren(donut._Row)


def test_the_total_is_what_the_caller_says(chart):
    chart.set_slices(make_slices([3, 1]), 4)
    assert chart.ring.total == 4
    chart.set_slices(make_slices([1]), 1)
    assert chart.ring.total == 1


def test_with_real_distribution_of_a_week(chart):
    rows = [
        logic.TaskRow(
            id=i, title="משימה", project_id=1 + i % 3, project_name=f"פרויקט {1 + i % 3}"
        ).derive(date(2026, 12, 10))
        for i in range(1, 31)
    ]
    slices = logic.distribution(rows, "project")
    chart.set_slices(slices, len(rows))
    assert [s.count for s in slices] == [10, 10, 10]
    assert slice_at_angle([s.count for s in slices], 60) == 0


# ------------------------------------------------------------------------------------------------ clicking


def click(widget, point: QPoint, button=Qt.MouseButton.LeftButton) -> None:
    """A real press and release of a mouse button at a point of the widget."""
    for kind in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonRelease):
        QApplication.sendEvent(
            widget,
            QMouseEvent(
                kind, QPointF(point), QPointF(widget.mapToGlobal(point)), button, button,
                Qt.KeyboardModifier.NoModifier,
            ),
        )  # fmt: skip


def press_key(widget, key) -> None:
    for kind in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
        QApplication.sendEvent(widget, QKeyEvent(kind, key, Qt.KeyboardModifier.NoModifier))


def test_clicking_a_slice_reports_that_slice(chart):
    slices = show(chart, [3, 1])
    chosen = []
    chart.slice_activated.connect(chosen.append)
    click(chart.ring, ring_point(chart, 45).toPoint())
    click(chart.ring, ring_point(chart, 300).toPoint())
    assert chosen == [slices[0], slices[1]]


def test_clicks_that_do_not_hit_a_slice_or_use_another_button_do_nothing(chart):
    show(chart, [3, 1])
    chosen = []
    chart.slice_activated.connect(chosen.append)
    click(chart.ring, chart.ring.geometry_of_ring()[0].toPoint())  # the hole
    click(chart.ring, QPoint(1, 1))  # a corner of the widget
    click(chart.ring, ring_point(chart, 45).toPoint(), Qt.MouseButton.RightButton)
    assert chosen == []


def test_unassigned_and_merged_slices_cannot_be_chosen(chart):
    slices = [logic.Slice(4, "דנה", 5, 50.0), logic.Slice(None, logic.UNASSIGNED_LABEL, 3, 30.0),
              logic.Slice("others", logic.OTHERS_LABEL, 2, 20.0)]  # fmt: skip
    chart.set_slices(slices, 10)
    chosen = []
    chart.slice_activated.connect(chosen.append)
    angles = middle_angles([5, 3, 2])
    for angle in angles[1:]:
        click(chart.ring, ring_point(chart, angle).toPoint())
    for row in chart.rows[1:]:
        click(row, QPoint(5, 5))
        press_key(row, Qt.Key.Key_Return)
    assert chosen == []
    click(chart.ring, ring_point(chart, angles[0]).toPoint())
    assert chosen == [slices[0]]


def test_a_legend_row_is_chosen_by_click_enter_and_space(chart):
    slices = show(chart, [3, 2, 1])
    chosen = []
    chart.slice_activated.connect(chosen.append)
    click(chart.rows[0], QPoint(5, 5))
    press_key(chart.rows[1], Qt.Key.Key_Return)
    press_key(chart.rows[2], Qt.Key.Key_Space)
    press_key(chart.rows[2], Qt.Key.Key_A)  # other keys do nothing
    assert chosen == slices


def test_the_pointer_is_a_hand_only_over_what_can_be_chosen(chart):
    slices = [logic.Slice(4, "דנה", 6, 60.0), logic.Slice(None, logic.UNASSIGNED_LABEL, 4, 40.0)]
    chart.set_slices(slices, 10)
    angles = middle_angles([6, 4])
    move_mouse(chart.ring, ring_point(chart, angles[0]).toPoint())
    assert chart.ring.cursor().shape() == Qt.CursorShape.PointingHandCursor
    move_mouse(chart.ring, ring_point(chart, angles[1]).toPoint())
    assert chart.ring.cursor().shape() == Qt.CursorShape.ArrowCursor
    assert chart.rows[0].cursor().shape() == Qt.CursorShape.PointingHandCursor
    assert chart.rows[1].cursor().shape() == Qt.CursorShape.ArrowCursor
