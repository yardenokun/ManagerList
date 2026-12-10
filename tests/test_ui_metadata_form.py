"""MetadataForm and its typed inputs: one widget per data type, typed round trips through the real services,
validation messages (the same words as the service), archived references, read-only handling and keyboard flow."""

from __future__ import annotations

import dataclasses
import re
from pathlib import Path

import pytest
from helpers_ui_worktypes import ensure_demo_type, type_text
from helpers_worktypes import make_choice_field, make_field, make_person, make_task, make_type
from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QAccessible, QColor, QKeyEvent
from PySide6.QtWidgets import QApplication, QDialog, QLabel, QLineEdit, QPlainTextEdit, QPushButton, QVBoxLayout

from researchmanager.core import people as people_service
from researchmanager.core import workspace as ws
from researchmanager.core import worktypes as wt
from researchmanager.core.constants import FIELD_TYPES
from researchmanager.errors import ReadOnlyWorkspace, ValidationError
from researchmanager.i18n import fmt_iso_date, has_key, ltr, t
from researchmanager.ui import theme
from researchmanager.ui.widgets.metadata_form import (
    MetadataForm,
    PersonOption,
    by_key,
    load_form_specs,
    load_people,
    make_editor,
    people_provider,
    rule_problem,
)
from researchmanager.ui.widgets.metadata_inputs import (
    MAX_VISIBLE_OPTIONS,
    MIN_TARGET,
    OPTION_ROW_HEIGHT,
    BoolInput,
    ChoiceItem,
    DateInput,
    MultiChoiceInput,
    NumberInput,
    chip_icon,
    disabled_input_css,
    ensure_hit_target,
    format_number,
    option_label,
    parse_number,
)
from researchmanager.ui.widgets.pickers import ChoiceCombo

ROOT = Path(__file__).resolve().parent.parent


class Env:
    """A work type with one field of every data type (plus a single and a multiple choice), and a form for it."""

    def __init__(self, session, qtbot, *, required: bool = False):
        self.session = session
        self.type_id = make_type(session)
        self.dana = make_person(session, "דנה כהן")
        self.avi = make_person(session, "אבי לוי")
        self.old_person = make_person(session, "רונית ישנה", archived=True)

        def add(key: str, kind: str, label: str, **kwargs) -> int:
            return make_field(session, self.type_id, kind, label, key=key, required=required, **kwargs)

        self.ids = {
            "txt": add("txt", "text", "שם קצר", rules={"max_length": 10}),
            "long": add("long", "longtext", "תיאור ארוך"),
            "num": add("num", "number", "כמות", unit="מ״ל", rules={"min": -5, "max": 100}),
            "dt": add("dt", "date", "תאריך יעד", rules={"min": "2020-01-01", "max": "2030-12-31"}),
            "flag": add("flag", "bool", "דגל"),
            "who": add("who", "person", "אחראי"),
            "res": add("res", "resource", "קישור"),
        }
        self.one, self.one_choices = make_choice_field(
            session, self.type_id, ("אלף", "בית", "גימל"), label="בחירה אחת", key="pick_one"
        )
        self.many, self.many_choices = make_choice_field(
            session, self.type_id, ("רגיל", "מהיר", "ישן"), multi=True, label="בחירה מרובה", key="pick_many"
        )
        self.one_key, self.many_key = "pick_one", "pick_many"
        self.form = MetadataForm(people=people_provider(session.conn))
        qtbot.addWidget(self.form)
        self.reload()

    def reload(self) -> None:
        self.form.set_fields(load_form_specs(self.session.conn, self.type_id))
        self.keys = self.form.keys()

    def label(self, key: str) -> str:
        return next(spec.label for spec in self.form.fields() if spec.key == key)

    def choice_key(self, field_id: int, index: int) -> str:
        return wt.get_field(self.session.conn, field_id).choices[index].key

    def service_message(self, values: dict) -> str:
        """What the real service says about ``values`` (it must refuse them)."""
        task = make_task(self.session, self.type_id)
        with pytest.raises(ValidationError) as info:
            wt.set_values(self.session, "task", task, values)
        return info.value.user_message()

    def combo_texts(self, key: str) -> list[str]:
        combo = self.form.editor_widget(key)
        return [combo.itemText(i) for i in range(combo.count())]


@pytest.fixture
def env(session, qtbot, rtl_app):
    return Env(session, qtbot)


@pytest.fixture
def required_env(session, qtbot, rtl_app):
    return Env(session, qtbot, required=True)


# ====================================================================================================== helpers


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("", (True, None)), ("   ", (True, None)), ("0", (True, 0.0)), ("-0", (True, 0.0)), ("12", (True, 12.0)),
        (" -12.5 ", (True, -12.5)), ("+3", (True, 3.0)), ("007", (True, 7.0)), ("0.0000001", (True, 1e-7)),
        ("5.", (False, None)), (".5", (False, None)), ("1e3", (False, None)), ("1,5", (False, None)),
        ("1 000", (False, None)), ("abc", (False, None)), ("--1", (False, None)), ("٣", (False, None)),
        ("NaN", (False, None)), ("inf", (False, None)), ("9" * 400, (False, None)),
    ],
)  # fmt: skip
def test_parse_number_is_strict_like_the_service(text, expected):
    assert parse_number(text) == expected


@pytest.mark.parametrize(
    ("value", "text"),
    [
        (0, "0"), (-0.0, "0"), (12, "12"), (12.0, "12"), (-12.5, "-12.5"), (1e-7, "0.0000001"),
        (1e22, "10000000000000000000000"), (2.5e-3, "0.0025"), (123456789.125, "123456789.125"),
    ],
)  # fmt: skip
def test_format_number_has_no_exponent_and_round_trips(value, text):
    assert format_number(value) == text
    assert parse_number(text) == (True, float(value) + 0.0)


def test_option_label_marks_archived_options_in_words():
    assert option_label("אלף", False) == "אלף"
    assert option_label("אלף", True) == t("metaform.archived_label", label="אלף")
    assert "בארכיון" in option_label("אלף", True)


def test_chip_icon_is_a_colour_chip_or_blank_of_the_same_size(rtl_app):
    colored = chip_icon("#b42318").pixmap(14, 14).toImage()
    blank = chip_icon(None).pixmap(14, 14).toImage()
    assert colored.pixelColor(7, 7).name().lower() == "#b42318" and colored.pixelColor(7, 7).alpha() == 255
    assert blank.size() == colored.size() and blank.pixelColor(7, 7).alpha() == 0


# ====================================================================================================== one widget per type


def test_one_widget_per_data_type(env):
    expected = {
        "txt": QLineEdit, "long": QPlainTextEdit, "num": NumberInput, "dt": DateInput, "flag": BoolInput,
        "who": ChoiceCombo, "res": QLineEdit, env.one_key: ChoiceCombo, env.many_key: MultiChoiceInput,
    }  # fmt: skip
    assert env.keys == list(expected)  # one editor per field, in field order
    for key, cls in expected.items():
        assert type(env.form.editor_widget(key)) is cls, key


def test_every_data_type_has_an_editor(session):
    type_id = make_type(session)
    spec = None
    for index, kind in enumerate(FIELD_TYPES):
        spec = wt.get_field(session.conn, make_field(session, type_id, kind, f"שדה {index}", key=f"fld_{index}"))
        editor = make_editor(spec)
        assert editor.spec is spec and editor.widget is not None
        assert editor.widget.accessibleName() == spec.label
    with pytest.raises(KeyError):
        make_editor(dataclasses.replace(spec, data_type="no_such_type"))


def test_form_follows_field_order_skips_archived_fields_and_marks_required(session, qtbot, rtl_app):
    type_id = make_type(session)
    make_field(session, type_id, "text", "ראשון", key="first", required=True)
    make_field(session, type_id, "text", "שני", key="second")
    gone = make_field(session, type_id, "text", "מושבת", key="gone")
    wt.archive_field(session, gone)
    form = MetadataForm()
    qtbot.addWidget(form)
    form.set_fields(wt.describe_fields(session.conn, type_id, include_archived=True))  # the archived spec is passed in
    assert form.keys() == ["first", "second"] and form.row_label("gone") is None
    assert form.row_label("first").text() == t("form.required_label", label="ראשון")
    assert form.row_label("second").text() == "שני"
    ids = [spec.id for spec in wt.describe_fields(session.conn, type_id)]
    wt.reorder_fields(session, type_id, ids[::-1])
    form.set_fields(load_form_specs(session.conn, type_id))
    assert form.keys() == ["second", "first"]


def test_form_without_fields_explains_itself(rtl_app, qtbot):
    form = MetadataForm()
    qtbot.addWidget(form)
    assert form.keys() == [] and form.values() == {} and form.validate() == [] and form.changed_values() == {}
    assert t("metaform.empty") in [label.text() for label in form.findChildren(QLabel)]
    form.set_fields([])
    assert t("metaform.empty") in [label.text() for label in form.findChildren(QLabel)]


def test_labels_and_help_text_are_plain_text(session, qtbot, rtl_app):
    type_id = make_type(session)
    make_field(session, type_id, "text", "תכולה <b>גבוהה</b> & נמוכה", key="mix", help_text="עזרה <i>כאן</i> & שם")
    form = MetadataForm()
    qtbot.addWidget(form)
    form.set_fields(load_form_specs(session.conn, type_id))
    label = form.row_label("mix")
    assert label.text() == "תכולה <b>גבוהה</b> & נמוכה" and label.textFormat() == Qt.TextFormat.PlainText
    helps = [w for w in form.findChildren(QLabel) if w.objectName() == "muted"]
    assert [w.text() for w in helps] == ["עזרה <i>כאן</i> & שם"]
    assert helps[0].textFormat() == Qt.TextFormat.PlainText


# ====================================================================================================== round trips


def test_every_type_round_trips_through_the_service(env):
    task = make_task(env.session, env.type_id)
    values = {
        "txt": "תא 7", "long": "שורה ראשונה\nשורה שנייה", "num": -3.25, "dt": "2026-03-05", "flag": False,
        "who": env.dana, env.one_key: env.one_choices[1], env.many_key: (env.many_choices[0], env.many_choices[1]),
    }  # fmt: skip
    env.form.set_values(values)
    assert env.form.values() == values  # the resource field is not part of the values
    assert env.form.validate() == []
    wt.set_values(env.session, "task", task, env.form.values())
    stored = by_key(load_form_specs(env.session.conn, env.type_id), wt.get_values(env.session.conn, "task", task))
    assert stored == values
    env.form.set_values(stored)
    assert env.form.values() == values and env.form.changed_values() == {}


def test_empty_form_gives_none_everywhere_and_clears_stored_values(env):
    task = make_task(env.session, env.type_id)
    wt.set_values(env.session, "task", task, {"txt": "x", "num": 5, "flag": True})
    env.form.set_values(by_key(env.form.fields(), wt.get_values(env.session.conn, "task", task)))
    assert env.form.values()["flag"] is True
    env.form.set_values({})
    assert all(value is None for value in env.form.values().values())
    assert set(env.form.values()) == set(env.keys) - {"res"}
    wt.set_values(env.session, "task", task, env.form.values())
    assert wt.get_values(env.session.conn, "task", task) == {}


def test_set_values_accepts_choice_keys_and_replaces_everything(env):
    env.form.set_values({"txt": "ישן", "num": 4})
    env.form.set_values({
        env.one_key: env.choice_key(env.one, 2),
        env.many_key: [env.choice_key(env.many, 0), env.choice_key(env.many, 2)],
    })  # fmt: skip
    values = env.form.values()
    assert values[env.one_key] == env.one_choices[2]
    assert values[env.many_key] == (env.many_choices[0], env.many_choices[2])
    assert values["txt"] is None and values["num"] is None  # a key that is not named is emptied
    env.form.set_values({"no_such_key": 1, "txt": "א"})  # unknown keys are ignored, not an error
    assert env.form.values()["txt"] == "א"


def test_text_is_trimmed_and_blank_is_none(env):
    env.form.editor_widget("txt").setText("   ")
    assert env.form.values()["txt"] is None
    env.form.editor_widget("txt").setText("  שלום  ")
    assert env.form.values()["txt"] == "שלום"
    long_text = env.form.editor_widget("long")
    long_text.setPlainText("\n\n  פסקה  \n\n")
    assert env.form.values()["long"] == "פסקה"
    long_text.setPlainText(" \n ")
    assert env.form.values()["long"] is None


def test_defaults_fill_choice_keys_numbers_and_dates(session, qtbot, rtl_app):
    type_id = make_type(session)
    make_field(session, type_id, "number", "כמות", key="qty", default=3)
    make_field(session, type_id, "date", "יעד", key="due", default="2026-02-01")
    one, ones = make_choice_field(session, type_id, ("אחד", "שניים"), label="בחירה", key="pick_one")
    many, manys = make_choice_field(session, type_id, ("א", "ב", "ג"), multi=True, label="רבים", key="pick_many")
    wt.update_field(session, one, default=wt.get_field(session.conn, one).choices[1].key)
    wt.update_field(session, many, default=[c.key for c in wt.get_field(session.conn, many).choices][::2])
    form = MetadataForm()
    qtbot.addWidget(form)
    form.set_fields(load_form_specs(session.conn, type_id))
    form.apply_defaults()
    values = form.values()
    assert values["qty"] == 3.0 and values["due"] == "2026-02-01"
    assert values["pick_one"] == ones[1] and values["pick_many"] == (manys[0], manys[2])
    assert form.changed_values() == {}  # defaults are the baseline of a new-item form


# ====================================================================================================== numbers


def test_number_field_can_be_empty_and_empty_is_not_zero(env):
    number = env.form.editor_widget("num")
    assert number.text() == "" and number.value() is None and env.form.values()["num"] is None
    number.edit.setText("0")
    assert env.form.values()["num"] == 0.0 and env.form.values()["num"] is not None
    number.edit.clear()
    assert env.form.values()["num"] is None


@pytest.mark.parametrize(
    ("typed", "expected"), [("-5", -5.0), ("100", 100.0), ("-0.5", -0.5), ("99.99", 99.99), ("+7", 7.0)]
)
def test_number_accepts_values_inside_the_rules_including_the_exact_bounds(env, typed, expected):
    env.form.editor_widget("num").edit.setText(typed)
    assert env.form.values()["num"] == expected and env.form.validate() == []
    wt.set_values(env.session, "task", make_task(env.session, env.type_id), {"num": env.form.values()["num"]})


@pytest.mark.parametrize("typed", ["-5.01", "-6", "-1000", "100.01", "101", "1000000"])
def test_number_bounds_use_the_words_of_the_service(env, typed):
    env.form.editor_widget("num").edit.setText(typed)
    message = env.service_message({"num": float(typed)})
    assert env.form.validate() == [("num", message)]
    assert env.label("num") in message


@pytest.mark.parametrize("typed", ["abc", "1,5", "5.", "1e3", "٣", "- 5", "٫"])
def test_number_text_that_is_not_a_number_is_reported_not_dropped(env, typed):
    number = env.form.editor_widget("num")
    number.edit.setText(typed)
    assert number.text() == typed and number.value() is None and not number.is_valid()
    assert env.form.validate() == [("num", t("metaform.err_number", field=env.label("num")))]


def test_number_unit_is_shown_next_to_the_field_isolated_ltr(env):
    number = env.form.editor_widget("num")
    assert number.unit_label.isVisibleTo(env.form) and number.unit_label.text() == ltr("מ״ל")
    assert number.edit.layoutDirection() == Qt.LayoutDirection.LeftToRight  # "-5" must not render as "5-"
    assert number.edit.property("rm_ltr") is True
    plain = NumberInput()
    assert not plain.unit_label.isVisibleTo(plain)
    plain.set_unit("°C")
    assert plain.unit_label.text() == ltr("°C")
    plain.set_unit(None)
    assert plain.unit_label.text() == ""


def test_number_input_signal_and_programmatic_set(rtl_app, qtbot):
    box = NumberInput(unit="°C")
    qtbot.addWidget(box)
    seen: list = []
    box.value_changed.connect(seen.append)
    box.set_value(2.5)
    assert box.text() == "2.5" and seen == [2.5]
    box.set_value(None)
    qtbot.keyClicks(box.edit, "-12")
    assert seen[1] is None and seen[-2:] == [-1.0, -12.0]
    assert box.value() == -12.0 and box.is_valid()
    box.clear()
    assert box.value() is None


# ====================================================================================================== text and dates


def test_text_length_rule_boundaries_match_the_service(env):
    env.form.editor_widget("txt").setText("א" * 10)
    assert env.form.validate() == []
    env.form.editor_widget("txt").setText("א" * 11)
    assert env.form.validate() == [("txt", env.service_message({"txt": "א" * 11}))]


def test_longtext_has_the_hard_limit_without_a_rule(env):
    spec = next(s for s in env.form.fields() if s.key == "long")
    assert rule_problem(spec, "x" * wt.LONGTEXT_MAX) is None
    assert rule_problem(spec, "x" * (wt.LONGTEXT_MAX + 1)) == t(
        "error.fieldvalue_too_long", field=spec.label, limit=wt.LONGTEXT_MAX
    )
    assert rule_problem(next(s for s in env.form.fields() if s.key == "txt"), "x" * 11) is not None


@pytest.mark.parametrize("iso", ["2020-01-01", "2030-12-31", "2025-06-15"])
def test_date_inside_the_bounds_is_fine(env, iso):
    env.form.editor_widget("dt").set_date_iso(iso)
    assert env.form.values()["dt"] == iso and env.form.validate() == []


@pytest.mark.parametrize(("iso", "limit"), [("2019-12-31", "2020-01-01"), ("2031-01-01", "2030-12-31")])
def test_date_outside_the_bounds_uses_the_words_of_the_service(env, iso, limit):
    env.form.editor_widget("dt").set_date_iso(iso)
    message = env.service_message({"dt": iso})
    assert env.form.validate() == [("dt", message)]
    assert fmt_iso_date(limit) in message


def test_date_can_be_emptied(env):
    edit = env.form.editor_widget("dt")
    assert env.form.values()["dt"] is None
    edit.set_date_iso("2026-03-05")
    assert env.form.values()["dt"] == "2026-03-05"
    edit.clear_button.click()
    assert env.form.values()["dt"] is None


def test_a_stored_value_that_breaks_a_tightened_rule_is_accepted_until_it_changes(env):
    """The same promise as the service: rules apply to values that are set from then on."""
    task = make_task(env.session, env.type_id)
    wt.set_values(env.session, "task", task, {"num": 90})
    wt.update_field(env.session, env.ids["num"], rules={"min": 0, "max": 50})
    env.reload()
    env.form.set_values(by_key(env.form.fields(), wt.get_values(env.session.conn, "task", task)))
    assert env.form.values()["num"] == 90.0 and env.form.validate() == []
    wt.set_values(env.session, "task", task, env.form.values())  # the service accepts the unchanged value as well
    env.form.editor_widget("num").edit.setText("91")
    assert [key for key, _ in env.form.validate()] == ["num"]
    env.form.editor_widget("num").edit.setText("90")
    assert env.form.validate() == []


# ====================================================================================================== yes / no


def test_bool_has_three_states_and_no_is_an_answer(env):
    box = env.form.editor_widget("flag")
    assert box.value() is None and env.form.values()["flag"] is None
    box.no_button.click()
    assert box.value() is False and env.form.values()["flag"] is False
    box.yes_button.click()
    assert box.value() is True
    box.clear_button.click()
    assert box.value() is None and not box.yes_button.isChecked() and not box.no_button.isChecked()
    box.set_value(False)
    assert box.no_button.isChecked() and box.value() is False
    box.set_value(None)
    assert box.value() is None


def test_bool_reports_each_change_once(rtl_app, qtbot):
    box = BoolInput()
    qtbot.addWidget(box)
    seen: list = []
    box.value_changed.connect(seen.append)
    box.yes_button.click()
    box.no_button.click()  # switching toggles two buttons but is one change
    box.clear()
    box.clear()
    assert seen == [True, False, None]


# ====================================================================================================== required


def test_every_required_type_reports_when_empty_and_a_resource_never_blocks(required_env):
    env = required_env
    problems = env.form.validate()
    assert [key for key, _ in problems] == ["txt", "long", "num", "dt", "flag", "who"]  # in field order
    for key, message in problems:
        assert message == t("metaform.err_required", field=env.label(key))
    assert "res" not in dict(problems)  # a required resource cannot be answered yet: the form must not trap the user


def test_required_fields_are_met_by_any_answer_including_zero_and_no(required_env):
    env = required_env
    env.form.set_values({"txt": "א", "long": "ב", "num": 0, "dt": "2026-01-01", "flag": False, "who": env.dana})
    assert env.form.validate() == []
    env.form.editor_widget("flag").clear()
    assert [key for key, _ in env.form.validate()] == ["flag"]


def test_whitespace_counts_as_empty_for_required_text(required_env):
    env = required_env
    env.form.editor_widget("txt").setText("    ")
    env.form.editor_widget("long").setPlainText("  \n ")
    assert {"txt", "long"} <= {key for key, _ in env.form.validate()}


def test_required_choice_and_multichoice(session, qtbot, rtl_app):
    type_id = make_type(session)
    make_choice_field(session, type_id, ("א", "ב"), label="חובה אחת", key="must_one", required=True)
    make_choice_field(session, type_id, ("ג", "ד"), multi=True, label="חובה רבות", key="must_many", required=True)
    form = MetadataForm()
    qtbot.addWidget(form)
    form.set_fields(load_form_specs(session.conn, type_id))
    assert [key for key, _ in form.validate()] == ["must_one", "must_many"]
    form.editor_widget("must_one").setCurrentIndex(1)
    assert [key for key, _ in form.validate()] == ["must_many"]
    form.editor_widget("must_many").checkboxes()[1].setChecked(True)
    assert form.validate() == []


def test_validate_marks_fields_inline_and_editing_clears_the_mark(required_env):
    env = required_env
    env.form.show()
    problems = env.form.validate()
    assert env.form.invalid_keys() == [key for key, _ in problems]
    assert env.form.error_label("txt").text() == dict(problems)["txt"] and env.form.error_label("txt").isVisible()
    assert env.form.editor_widget("txt").styleSheet() != ""
    env.form.editor_widget("txt").setText("מילוי")
    assert "txt" not in env.form.invalid_keys() and not env.form.error_label("txt").isVisible()
    assert env.form.editor_widget("txt").styleSheet() == ""
    assert env.form.validate(mark=False)  # nothing is (re)marked...
    assert "num" in env.form.invalid_keys()  # ...but the marks of the first call stay until the field is edited
    env.form.clear_invalid()
    assert env.form.invalid_keys() == []


# ====================================================================================================== choices


def test_choice_offers_live_options_and_hides_archived_ones(env):
    assert env.combo_texts(env.one_key) == [t("widgets.none_option"), "אלף", "בית", "גימל"]
    wt.archive_choice(env.session, env.one_choices[2])
    env.reload()
    assert env.combo_texts(env.one_key) == [t("widgets.none_option"), "אלף", "בית"]


def test_a_stored_archived_choice_stays_visible_dimmed_and_selected(env):
    task = make_task(env.session, env.type_id)
    stored = {env.one_key: env.one_choices[2], env.many_key: [env.many_choices[2], env.many_choices[0]]}
    wt.set_values(env.session, "task", task, stored)
    wt.archive_choice(env.session, env.one_choices[2])
    wt.archive_choice(env.session, env.many_choices[2])
    env.reload()
    env.form.set_values(by_key(env.form.fields(), wt.get_values(env.session.conn, "task", task)))
    archived = t("metaform.archived_label", label="גימל")
    combo = env.form.editor_widget(env.one_key)
    assert combo.currentText() == archived and combo.value() == env.one_choices[2]
    brush = combo.itemData(combo.currentIndex(), Qt.ItemDataRole.ForegroundRole)
    assert brush.color().name() == QColor(theme.current().muted).name()  # dimmed
    multi = env.form.editor_widget(env.many_key)
    shown = {box.text(): box.isChecked() for box in multi.checkboxes()}
    assert shown == {"רגיל": True, "מהיר": False, t("metaform.archived_label", label="ישן"): True}
    assert env.form.values()[env.many_key] == (env.many_choices[0], env.many_choices[2])
    assert env.form.validate() == []
    wt.set_values(env.session, "task", task, env.form.values())  # the service keeps a stored archived choice
    assert wt.get_values(env.session.conn, "task", task)[env.many] == (env.many_choices[0], env.many_choices[2])
    env.form.set_values({})  # a record that does not hold it no longer offers the archived options
    assert [box.text() for box in env.form.editor_widget(env.many_key).checkboxes()] == ["רגיל", "מהיר"]
    assert archived not in env.combo_texts(env.one_key)


def test_a_choice_id_the_spec_does_not_know_stays_visible_and_is_kept(env):
    env.form.set_values({env.one_key: 987654, env.many_key: [env.many_choices[0], 987655]})
    combo = env.form.editor_widget(env.one_key)
    assert combo.value() == 987654 and combo.currentText() == t("metaform.choice_unknown")
    assert env.form.values()[env.many_key] == (env.many_choices[0], 987655)  # saving cannot silently drop it
    env.form.set_values({env.one_key: "no_such_key"})  # an unknown KEY cannot become an id
    assert env.form.values()[env.one_key] is None


def test_choice_options_show_their_colour_chip(session, qtbot, rtl_app):
    type_id = make_type(session)
    field, ids = make_choice_field(session, type_id, ("אדום", "ללא"), label="צבעים", key="colors")
    wt.recolor_choice(session, ids[0], "#b42318")
    form = MetadataForm()
    qtbot.addWidget(form)
    form.set_fields(load_form_specs(session.conn, type_id))
    combo = form.editor_widget("colors")
    assert combo.itemIcon(1).pixmap(14, 14).toImage().pixelColor(7, 7).name().lower() == "#b42318"
    assert combo.itemIcon(2).pixmap(14, 14).toImage().pixelColor(7, 7).alpha() == 0


def test_multichoice_input_keeps_ticked_options_when_the_list_is_refreshed(rtl_app, qtbot):
    box = MultiChoiceInput()
    qtbot.addWidget(box)
    box.set_choices([ChoiceItem(1, "א"), ChoiceItem(2, "ב"), ChoiceItem(3, "ג", True)])
    box.set_values([2, 3])
    assert box.values() == (2, 3)
    box.set_choices([ChoiceItem(2, "ב"), ChoiceItem(4, "ד")])
    assert box.values() == (2,)
    box.set_choices([ChoiceItem(1, "א & ב")])
    assert box.checkboxes()[0].text() == "א && ב"  # a single '&' would turn into a mnemonic


def test_multichoice_input_scrolls_instead_of_growing(rtl_app, qtbot):
    box = MultiChoiceInput()
    qtbot.addWidget(box)
    box.set_choices([ChoiceItem(i, f"אפשרות {i}") for i in range(40)])
    box.show()
    assert box._area.maximumHeight() == MAX_VISIBLE_OPTIONS * OPTION_ROW_HEIGHT + 12 and len(box.checkboxes()) == 40
    box.checkboxes()[39].setChecked(True)
    assert box.values() == (39,)
    box.set_choices([])
    assert box.values() == () and box.checkboxes() == []


# ====================================================================================================== people


def test_person_field_offers_active_people_plus_the_stored_archived_one(env):
    names = env.combo_texts("who")
    assert names[0] == t("widgets.none_option") and "דנה כהן" in names and "אבי לוי" in names
    assert not any("רונית" in name for name in names)
    env.form.set_values({"who": env.old_person})
    combo = env.form.editor_widget("who")
    assert combo.value() == env.old_person and combo.currentText() == t("metaform.archived_label", label="רונית ישנה")
    assert env.form.values()["who"] == env.old_person and env.form.validate() == []
    env.form.set_values({"who": 424242})  # no such person any more: still shown, still kept
    assert env.form.editor_widget("who").currentText() == t("metaform.person_unknown")
    assert env.form.values()["who"] == 424242
    env.form.set_values({"who": env.avi})
    assert env.form.editor_widget("who").currentText() == "אבי לוי"


def test_a_new_person_appears_when_the_provider_is_set_again(env):
    newcomer = make_person(env.session, "נועה חדשה")
    env.form.set_people_provider(people_provider(env.session.conn))
    combo = env.form.editor_widget("who")
    assert "נועה חדשה" in env.combo_texts("who") and newcomer in [combo.itemData(i) for i in range(combo.count())]


def test_person_field_works_with_an_injected_provider_and_without_one(session, qtbot, rtl_app):
    type_id = make_type(session)
    make_field(session, type_id, "person", "אחראי", key="boss")
    specs = load_form_specs(session.conn, type_id)
    injected = MetadataForm(people=lambda: [PersonOption(7, "בדיקה א"), PersonOption(8, "בדיקה ב", True)])
    qtbot.addWidget(injected)
    injected.set_fields(specs)
    combo = injected.editor_widget("boss")
    assert [combo.itemData(i) for i in range(combo.count())] == [None, 7]
    bare = MetadataForm()
    qtbot.addWidget(bare)
    bare.set_fields(specs)
    assert bare.editor_widget("boss").count() == 1  # only "none": nothing to choose from, and nothing invented


def test_load_people_lists_everyone_with_the_archived_flag(session):
    active = make_person(session, "שרה אקטיבית")
    gone = make_person(session, "יוסי בארכיון", archived=True)
    options = {option.id: option for option in load_people(session.conn)}
    assert options[active] == PersonOption(active, "שרה אקטיבית", False)
    assert options[gone] == PersonOption(gone, "יוסי בארכיון", True)


# ====================================================================================================== resource


def test_a_resource_is_disabled_explained_and_never_returned(env):
    editor = env.form.editor("res")
    assert editor.editable is False and not editor.widget.isEnabled()
    assert editor.widget.text() == t("metaform.resource_none") and editor.note == t("metaform.resource_later")
    env.form.set_values({"res": 12})
    assert editor.widget.text() == t("metaform.resource_linked")
    assert "res" not in env.form.values() and "res" not in env.form.changed_values()
    env.form.set_read_only(False)
    assert not editor.widget.isEnabled()  # enabling the form never enables it
    assert t("metaform.resource_later") in [w.text() for w in env.form.findChildren(QLabel)]


def test_saving_the_form_cannot_clear_a_stored_resource_link(env):
    task = make_task(env.session, env.type_id)
    wt.set_values(env.session, "task", task, {"res": 55, "txt": "א"})
    env.form.set_values(by_key(env.form.fields(), wt.get_values(env.session.conn, "task", task)))
    assert env.form.editor("res").widget.text() == t("metaform.resource_linked")
    env.form.editor_widget("txt").setText("ב")
    wt.set_values(env.session, "task", task, env.form.values())
    assert wt.get_values(env.session.conn, "task", task)[env.ids["res"]] == 55


# ====================================================================================================== service errors, signals


def test_messages_and_units_are_plain_text(session, qtbot, rtl_app):
    type_id = make_type(session)
    make_field(session, type_id, "number", "<img src=//host/x.png>", key="hostile", unit="<b>מ״ל</b>", rules={"max": 5})
    form = MetadataForm()
    qtbot.addWidget(form)
    form.set_fields(load_form_specs(session.conn, type_id))
    form.editor_widget("hostile").edit.setText("9")
    assert [key for key, _ in form.validate()] == ["hostile"]
    error = form.error_label("hostile")
    assert error.textFormat() == Qt.TextFormat.PlainText and "<img src=//host/x.png>" in error.text()
    assert form.editor_widget("hostile").unit_label.textFormat() == Qt.TextFormat.PlainText


def test_a_service_refusal_is_shown_under_the_field_it_names(env):
    task = make_task(env.session, env.type_id)
    env.form.editor_widget("num").edit.setText("500")
    with pytest.raises(ValidationError) as info:
        wt.set_values(env.session, "task", task, env.form.values())
    assert env.form.mark_error(info.value) is True
    assert env.form.error_label("num").text() == info.value.user_message() and env.form.invalid_keys() == ["num"]
    assert env.form.mark_error(ValidationError("duplicate_name")) is False  # names no field: the host shows it
    assert env.form.mark_invalid("no_such_key", "x") is False


def test_value_changed_names_the_edited_field_and_loading_is_silent(env):
    seen: list[str] = []
    env.form.value_changed.connect(seen.append)
    env.form.set_values({"txt": "א", "num": 3, "flag": True, "who": env.dana, env.one_key: env.one_choices[0]})
    assert seen == []
    env.form.editor_widget("txt").setText("ב")
    env.form.editor_widget("flag").no_button.click()
    env.form.editor_widget("num").edit.setText("4")
    env.form.editor_widget(env.many_key).checkboxes()[0].setChecked(True)
    env.form.editor_widget("dt").set_date_iso("2026-05-05")
    env.form.editor_widget(env.one_key).set_value(env.one_choices[1])
    assert seen == ["txt", "flag", "num", env.many_key, "dt", env.one_key]
    assert set(env.form.changed_values()) == set(seen)


def test_changed_values_compares_with_the_baseline(env):
    env.form.set_values({"txt": "א", "num": 3})
    assert env.form.changed_values() == {}
    env.form.editor_widget("txt").setText("ב")
    env.form.editor_widget("num").edit.clear()
    assert env.form.changed_values() == {"txt": "ב", "num": None}


# ====================================================================================================== read-only


def test_read_only_disables_every_editor_and_back(env):
    env.form.set_read_only(True)
    assert env.form.is_read_only()
    assert not any(env.form.editor(key).widget.isEnabled() for key in env.keys)
    env.form.set_values({"txt": "א"})  # still shows values
    assert env.form.values()["txt"] == "א"
    env.form.set_read_only(False)
    assert all(env.form.editor(key).widget.isEnabled() for key in env.keys if key != "res")
    env.form.set_read_only(True)
    env.reload()  # rebuilding keeps the mode
    assert not env.form.editor("txt").widget.isEnabled()


def test_a_read_only_session_loads_the_form_and_the_service_refuses_edits(make_workspace, qtbot, rtl_app):
    path = make_workspace()
    writer = ws.open_workspace(path, read_only=False, actor="בודק")
    try:
        type_id, people = ensure_demo_type(writer)
        task = make_task(writer, type_id)
        wt.set_values(writer, "task", task, {"exp_id": "ניסוי 1", "runs": 4, "calibrated": False})
    finally:
        writer.close()
    reader = ws.open_workspace(path, read_only=True, actor="בודק")
    try:
        form = MetadataForm(people=people_provider(reader.conn))
        qtbot.addWidget(form)
        form.set_fields(load_form_specs(reader.conn, type_id))
        form.set_values(by_key(form.fields(), wt.get_values(reader.conn, "task", task)))
        form.set_read_only(True)
        assert form.values()["exp_id"] == "ניסוי 1" and form.values()["runs"] == 4.0
        assert form.values()["calibrated"] is False
        assert not any(form.editor(key).widget.isEnabled() for key in form.keys())
        assert "legacy_serial" not in form.keys()  # the archived field is not shown
        operator = form.editor_widget("operator")
        assert any("דנה כהן" in operator.itemText(i) for i in range(operator.count()))
        with pytest.raises(ReadOnlyWorkspace):
            wt.set_values(reader, "task", task, {"exp_id": "אחר"})
    finally:
        reader.close()


# ====================================================================================================== keyboard


def test_tab_order_follows_the_field_order(env):
    env.form.show()
    chain = env.form.focus_order()
    assert len(chain) > len(env.keys)  # composite editors contribute several stops
    members, seen, widget = set(chain), [], chain[0]
    for _ in range(10_000):
        if widget in members and widget not in seen:
            seen.append(widget)
        widget = widget.nextInFocusChain()
        if widget is chain[0]:
            break
    assert seen == chain
    firsts = [env.form.editor(key).focus_chain()[0] for key in env.keys]
    assert [chain.index(w) for w in firsts] == sorted(chain.index(w) for w in firsts)


def test_editors_expose_the_stops_a_keyboard_user_needs(env):
    flag = env.form.editor_widget("flag")
    assert env.form.editor("flag").focus_chain() == [flag.yes_button, flag.no_button, flag.clear_button]
    assert env.form.editor("num").focus_widget() is env.form.editor_widget("num").edit
    assert env.form.editor("dt").focus_chain()[0] is env.form.editor_widget("dt").edit
    assert env.form.editor(env.many_key).focus_chain() == env.form.editor_widget(env.many_key).checkboxes()
    assert env.form.editor_widget("long").tabChangesFocus()


def test_keyboard_only_fill_in(env, qtbot):
    env.form.show()
    qtbot.waitExposed(env.form)
    text = env.form.editor("txt").focus_widget()
    text.setFocus()
    type_text(text, "תא 3")
    assert env.form.values()["txt"] == "תא 3"
    number = env.form.editor("num").focus_widget()
    number.setFocus()
    qtbot.keyClicks(number, "-2.5")
    assert env.form.values()["num"] == -2.5
    box = env.form.editor_widget(env.many_key).checkboxes()[1]
    box.setFocus()
    qtbot.keyClick(box, Qt.Key.Key_Space)
    assert env.form.values()[env.many_key] == (env.many_choices[1],)
    yes = env.form.editor_widget("flag").yes_button
    yes.setFocus()
    qtbot.keyClick(yes, Qt.Key.Key_Space)
    assert env.form.values()["flag"] is True


# ====================================================================================================== layout


def test_a_long_form_scrolls_and_reveals_the_first_problem(session, qtbot, rtl_app):
    type_id = make_type(session)
    for index in range(30):
        make_field(session, type_id, "text", f"שדה מספר {index + 1}", key=f"fld_{index + 1:02d}", required=index == 29)
    form = MetadataForm()
    qtbot.addWidget(form)
    form.set_fields(load_form_specs(session.conn, type_id))
    form.resize(700, 400)
    form.show()
    qtbot.waitExposed(form)
    bar = form._scroll.verticalScrollBar()
    assert bar.maximum() > 0 and bar.value() == 0
    assert form.validate() == [("fld_30", t("metaform.err_required", field="שדה מספר 30"))]
    assert bar.value() > 0  # the only problem is the last field: it was scrolled into view


def test_labels_sit_on_the_right_of_their_fields_in_the_rtl_form(env, qtbot):
    env.form.resize(900, 700)
    env.form.show()
    qtbot.waitExposed(env.form)
    label = env.form.row_label("txt")
    editor = env.form.editor_widget("txt")
    assert label.mapTo(env.form, label.rect().center()).x() > editor.mapTo(env.form, editor.rect().center()).x()


# ====================================================================================================== dates the picker cannot show


def _picked(box: DateInput) -> list:
    """Record ``date_iso()`` at every ``changed`` signal (a handler must already see the kept date)."""
    seen: list = []
    box.changed.connect(lambda: seen.append(box.date_iso()))
    return seen


@pytest.mark.parametrize("iso", ["1850-03-04", "2300-12-31", "0001-01-01", "9999-12-31", "1900-01-01"])
def test_a_date_outside_the_pickers_range_is_shown_kept_and_returned(rtl_app, qtbot, iso):
    box = DateInput()
    qtbot.addWidget(box)
    box.set_date_iso(iso)
    assert box.date_iso() == iso and box.has_kept_date()
    assert box.edit.text() == fmt_iso_date(iso)  # the field says what is stored ...
    assert box.edit.toolTip() == t("metaform.date_kept_hint")  # ... and why it cannot be edited like the others


@pytest.mark.parametrize("iso", ["1900-01-02", "2000-02-29", "2200-12-31", "2026-07-05T10:30:00"])
def test_a_date_inside_the_range_is_an_ordinary_value(rtl_app, qtbot, iso):
    box = DateInput()
    qtbot.addWidget(box)
    box.set_date_iso(iso)
    assert box.date_iso() == iso[:10] and not box.has_kept_date()
    assert box.edit.toolTip() == ""


@pytest.mark.parametrize("junk", [None, "", " ", "abc", "2026-13-45", "2026-02-30", "26-1-1", "2026/01/05", 5, b"x"])
def test_something_that_is_not_a_date_leaves_the_field_empty(rtl_app, qtbot, junk):
    box = DateInput()
    qtbot.addWidget(box)
    box.set_date_iso("1850-01-01")
    box.set_date_iso(junk)
    assert box.date_iso() is None and not box.has_kept_date()
    assert box.edit.text() == t("common.no_date")


def test_a_kept_date_is_dropped_by_clearing_or_by_picking_and_both_are_announced(rtl_app, qtbot):
    box = DateInput()
    qtbot.addWidget(box)
    seen = _picked(box)
    box.set_date_iso("1850-03-04")
    assert seen == ["1850-03-04"] or seen == []  # loading a value that is already shown announces nothing new
    seen.clear()
    box.clear_button.click()
    assert box.date_iso() is None and not box.has_kept_date() and seen == [None]
    assert box.edit.text() == t("common.no_date") and box.edit.toolTip() == ""
    box.set_date_iso("2300-01-01")
    seen.clear()
    box.set_date_iso("2024-05-06")  # another date replaces it
    assert box.date_iso() == "2024-05-06" and not box.has_kept_date() and seen == ["2024-05-06"]
    box.set_date_iso("1850-03-04")  # and back: the shown date becomes the kept one at once
    assert seen[-1] == "1850-03-04" and box.date_iso() == "1850-03-04"
    box.set_date_iso(None)
    assert box.date_iso() is None and not box.has_kept_date()


def test_typing_a_new_date_over_a_kept_one_replaces_it(rtl_app, qtbot):
    from PySide6.QtCore import QDate

    box = DateInput()
    qtbot.addWidget(box)
    box.set_date_iso("1850-03-04")
    box.edit.setDate(QDate(2025, 1, 31))  # what the calendar popup / the spin buttons do
    assert box.date_iso() == "2025-01-31" and not box.has_kept_date()
    box.clear_button.click()
    assert box.date_iso() is None


def test_the_form_keeps_stored_dates_outside_the_range_and_a_user_can_clear_them(session, qtbot, rtl_app):
    type_id = make_type(session)
    early = make_field(session, type_id, "date", "תאריך עתיק", key="early")
    late = make_field(session, type_id, "date", "תאריך רחוק", key="late")
    note = make_field(session, type_id, "text", "הערה", key="note")
    task = make_task(session, type_id)
    wt.set_values(session, "task", task, {"early": "1850-03-04", "late": "2300-12-31"})
    specs = load_form_specs(session.conn, type_id)
    form = MetadataForm()
    qtbot.addWidget(form)
    form.set_fields(specs)
    form.set_values(by_key(specs, wt.get_values(session.conn, "task", task)))
    assert form.changed_values() == {} and form.validate() == []
    form.editor("note").set_value("עודכן")
    wt.set_values(session, "task", task, form.values())  # everything the form returns, after an unrelated edit
    stored = wt.get_values(session.conn, "task", task)
    assert (stored[early], stored[late], stored[note]) == ("1850-03-04", "2300-12-31", "עודכן")
    form.editor_widget("early").clear_button.click()  # the user clears one of them on purpose
    assert form.changed_values() == {"early": None, "note": "עודכן"}
    wt.set_values(session, "task", task, form.values())
    stored = wt.get_values(session.conn, "task", task)
    assert early not in stored and stored[late] == "2300-12-31"


def test_a_date_rule_outside_the_pickers_range_survives_editing_the_label(session, qtbot, rtl_app):
    from researchmanager.ui.editors.field_dialog import FieldDialog

    type_id = make_type(session)
    field_id = wt.create_field(session, type_id, "תאריך מסמך", "date", rules={"min": "0900-05-01", "max": "2300-12-31"})
    dialog = FieldDialog(session, type_id, field_id=field_id)
    qtbot.addWidget(dialog)
    assert dialog.min_date.edit.text() == fmt_iso_date("0900-05-01")  # shown, not empty
    dialog.label_edit.setText("תאריך מסמך עדכני")
    dialog.accept()
    assert dict(wt.get_field(session.conn, field_id).rules) == {"min": "0900-05-01", "max": "2300-12-31"}
    dialog2 = FieldDialog(session, type_id, field_id=field_id)
    qtbot.addWidget(dialog2)
    dialog2.max_date.clear_button.click()  # dropping a bound is a deliberate act and works
    dialog2.accept()
    assert dict(wt.get_field(session.conn, field_id).rules) == {"min": "0900-05-01"}


# ====================================================================================================== the Tab key


def _press_tab(*, shift: bool = False, ctrl: bool = False):
    target = QApplication.focusWidget()
    assert target is not None
    key = Qt.Key.Key_Backtab if shift else Qt.Key.Key_Tab
    mods = Qt.KeyboardModifier.NoModifier
    if shift:
        mods |= Qt.KeyboardModifier.ShiftModifier
    if ctrl:
        mods |= Qt.KeyboardModifier.ControlModifier
    for kind in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
        QApplication.sendEvent(target, QKeyEvent(kind, key, mods))
    QApplication.processEvents()
    return QApplication.focusWidget()


def _host(qtbot, middle):
    host = QDialog()
    qtbot.addWidget(host)
    layout = QVBoxLayout(host)
    before, after = QLineEdit(), QPushButton("אחרי")
    for widget in (before, middle, after):
        layout.addWidget(widget)
    host.resize(700, 900)
    host.show()
    host.activateWindow()
    qtbot.waitUntil(host.isActiveWindow, timeout=3000)
    host.before, host.after = before, after  # type: ignore[attr-defined]
    return host


def test_tab_leaves_an_empty_date_at_once_and_still_walks_the_sections_of_a_set_one(rtl_app, qtbot):
    box = DateInput()
    host = _host(qtbot, box)
    before, after = host.before, host.after
    box.edit.setFocus()
    QApplication.processEvents()
    assert _press_tab() is box.clear_button  # empty: straight to the next stop (the clear button takes Tab)
    box.edit.setFocus()
    box.set_date_iso("2025-03-04")
    stops = {_press_tab() is box.edit for _ in range(2)}  # a set date keeps Qt's section editing: day -> month -> year
    assert stops == {True}


def test_shift_tab_and_modified_tabs_are_left_to_qt(rtl_app, qtbot):
    box = DateInput()
    host = _host(qtbot, box)
    before = host.before
    box.edit.setFocus()
    assert _press_tab(shift=True) is before  # backwards already worked
    box.edit.setFocus()
    assert _press_tab(ctrl=True) is box.edit  # Ctrl+Tab is not "next control" for a date field


def test_tab_skips_a_disabled_or_hidden_next_control(rtl_app, qtbot):
    box = DateInput()
    host = _host(qtbot, box)
    before, after = host.before, host.after
    box.clear_button.setEnabled(False)
    box.edit.setFocus()
    assert _press_tab() is after


def test_a_form_with_every_kind_of_field_is_walked_by_tab_in_field_order_and_left(session, qtbot, rtl_app):
    type_id, people = ensure_demo_type(session)
    form = MetadataForm(people=people_provider(session.conn))
    form.set_fields(load_form_specs(session.conn, type_id))
    host = _host(qtbot, form)
    after = host.after
    visited = []
    for _ in range(60):
        now = _press_tab()
        visited.append(now)
        if now is after:
            break
    assert visited[-1] is after, "Tab never leaves the form"
    inside = [w for w in visited[:-1]]
    no_button = form.editor_widget("calibrated").no_button  # yes / no are one stop: the arrow keys switch inside
    expected = [w for w in form.focus_order() if w.isEnabled() and w is not no_button]
    assert inside == expected  # exactly the form's stops, in field order, once each


def test_the_option_list_scroll_area_and_the_form_scroll_area_are_not_tab_stops(session, qtbot, rtl_app):
    from PySide6.QtWidgets import QScrollArea

    type_id, _people = ensure_demo_type(session)
    form = MetadataForm()
    qtbot.addWidget(form)
    form.set_fields(load_form_specs(session.conn, type_id))
    form.show()
    areas = form.findChildren(QScrollArea)
    assert len(areas) >= 2
    assert all(area.focusPolicy() == Qt.FocusPolicy.NoFocus for area in areas)


# ====================================================================================================== names and targets


def _name(widget) -> str:
    return QAccessible.queryAccessibleInterface(widget).text(QAccessible.Text.Name)


def test_composite_inputs_keep_their_visible_text_in_their_names(env, qtbot):
    env.form.show()
    flag = env.form.editor_widget("flag")
    label = env.label("flag")
    assert _name(flag.yes_button) == f"{label}: {t('common.yes')}" and _name(flag.no_button) == f"{label}: {t('common.no')}"
    options = env.form.editor_widget(env.many_key).checkboxes()
    assert [_name(box) for box in options] == [f"{env.label(env.many_key)}: {text}" for text in ("רגיל", "מהיר", "ישן")] or all(
        text in _name(box) for text, box in zip(("רגיל", "מהיר", "ישן"), options, strict=False)
    )
    assert _name(env.form.editor("num").focus_widget()) == env.label("num")
    assert _name(env.form.editor("dt").focus_widget()) == env.label("dt")
    assert _name(env.form.editor("txt").focus_widget()) == env.label("txt")


def test_an_option_refresh_keeps_the_names_of_the_boxes(rtl_app, qtbot):
    options = MultiChoiceInput()
    qtbot.addWidget(options)
    options.set_accessible_context("ציוד")
    options.set_choices([ChoiceItem(1, "מיקרוסקופ"), ChoiceItem(2, "ישן & מיושן", True)])
    assert [_name(box) for box in options.checkboxes()] == ["ציוד: מיקרוסקופ", f"ציוד: {option_label('ישן & מיושן', True)}"]


def test_radio_buttons_and_check_boxes_are_at_least_the_minimum_target_high(rtl_app, qtbot):
    boolean = BoolInput()
    options = MultiChoiceInput()
    options.set_choices([ChoiceItem(1, "אחת")])
    for widget in (boolean, options):
        qtbot.addWidget(widget)
        widget.show()
    heights = [boolean.yes_button.height(), boolean.no_button.height(), options.checkboxes()[0].height()]
    assert min(heights) >= MIN_TARGET
    box = QLabel()
    ensure_hit_target(box)
    assert box.minimumHeight() == MIN_TARGET


# ====================================================================================================== layout of the rows


def test_a_one_line_field_is_level_with_its_label_and_a_tall_one_is_aligned_at_the_top(session, qtbot, rtl_app):
    type_id, _people = ensure_demo_type(session)
    form = MetadataForm(people=people_provider(session.conn))
    qtbot.addWidget(form)
    form.set_fields(load_form_specs(session.conn, type_id))
    form.resize(900, 1000)
    form.show()
    qtbot.wait(20)

    def centre(widget):
        return widget.mapTo(form, widget.rect().center()).y()

    for key in ("exp_id", "runs", "run_date", "outcome", "operator", "calibrated"):
        label, editor = form.row_label(key), form.editor_widget(key)
        assert abs(centre(label) - centre(editor)) <= 4, key
    for key in ("question", "equipment"):  # long text and the option list: the label stays with the first line
        label, editor = form.row_label(key), form.editor_widget(key)
        assert label.mapTo(form, label.rect().topLeft()).y() - editor.mapTo(form, editor.rect().topLeft()).y() <= 4, key


def test_all_labels_of_a_form_share_one_width_and_normal_labels_do_not_wrap(session, qtbot, rtl_app):
    type_id = make_type(session)
    make_field(session, type_id, "text", "קצר", key="short")
    make_field(session, type_id, "number", "שם מלא של המפעיל בניסוי", key="long")
    make_field(session, type_id, "text", "ש" * 150, key="huge")
    form = MetadataForm()
    qtbot.addWidget(form)
    form.set_fields(load_form_specs(session.conn, type_id))
    form.resize(800, 500)
    form.show()
    qtbot.wait(20)
    widths = {form.row_label(key).width() for key in form.keys()}
    assert len(widths) == 1 and widths.pop() <= 240
    long_label = form.row_label("long")
    assert long_label.height() < 2 * long_label.fontMetrics().height()
    assert form.row_label("huge").toolTip() in ("", "ש" * 150)  # an extreme label is clipped, never the others


def test_the_form_keeps_its_gap_to_the_scroll_bar_on_the_side_of_the_bar(session, qtbot, rtl_app):
    type_id, _people = ensure_demo_type(session)
    form = MetadataForm()
    qtbot.addWidget(form)
    form.set_fields(load_form_specs(session.conn, type_id))
    form.resize(740, 300)
    form.show()
    qtbot.wait(20)
    inner = form._scroll.widget().layout().contentsMargins()
    assert (inner.left(), inner.right()) == (8, 0)  # RTL: the bar is on the left


# ====================================================================================================== looks and theme


def test_disabled_inputs_are_tinted_and_the_look_follows_the_theme(session, qtbot, rtl_app):
    form = MetadataForm()
    qtbot.addWidget(form)
    assert form.styleSheet() == disabled_input_css() and theme.current().surface_alt in form.styleSheet()
    from researchmanager.ui import theme as theme_module

    try:
        theme_module.apply_theme(rtl_app, "dark")
        qtbot.wait(10)
        assert form.styleSheet() == disabled_input_css() and theme_module.DARK.surface_alt in form.styleSheet()
    finally:
        theme_module.apply_theme(rtl_app, "light")
    assert theme_module.LIGHT.surface_alt in disabled_input_css()


# ====================================================================================================== defaults and references


def test_apply_defaults_skips_archived_or_unknown_choices_and_people_like_the_service(session, qtbot, rtl_app):
    type_id = make_type(session)
    one, one_ids = make_choice_field(session, type_id, ("אלף", "בית"), label="אחת", key="one")
    many, many_ids = make_choice_field(
        session, type_id, ("רגיל", "מהיר", "ישן"), multi=True, label="רבות", key="many"
    )
    gone, other = make_person(session, "עזב"), make_person(session, "נשאר")
    make_field(session, type_id, "person", "אחראי", key="who", default=other)
    make_field(session, type_id, "person", "ממלא מקום", key="deputy", default=gone)
    wt.update_field(session, one, default=wt.get_field(session.conn, one).choice(one_ids[0]).key)
    keys = [wt.get_field(session.conn, many).choice(i).key for i in many_ids]
    wt.update_field(session, many, default=keys[:2])
    people_service.archive_person(session, gone)

    def filled(specs):
        form = MetadataForm(people=people_provider(session.conn))
        qtbot.addWidget(form)
        form.set_fields(specs)
        form.apply_defaults()
        return form

    specs = load_form_specs(session.conn, type_id)
    form = filled(specs)  # the archived person is skipped, the live defaults are preselected
    assert form.values() == {"one": one_ids[0], "many": tuple(many_ids[:2]), "who": other, "deputy": None}
    assert form.changed_values() == {}

    def archived(spec, ids):  # a spec that still lists an archived option as the default (a direct database write)
        choices = tuple(dataclasses.replace(c, archived=c.id in ids) for c in spec.choices)
        return dataclasses.replace(spec, choices=choices)

    stale = [
        archived(spec, {one_ids[0]}) if spec.key == "one" else archived(spec, {many_ids[0]}) if spec.key == "many" else spec
        for spec in specs
    ]
    assert filled(stale).values()["one"] is None  # the archived single choice is not preselected
    assert filled(stale).values()["many"] == (many_ids[1],)  # a multiple choice keeps the part that is still live
    unknown = [
        dataclasses.replace(spec, default=("zzz_unknown",) if spec.key == "many" else "zzz_unknown")
        if spec.key in ("one", "many")
        else spec
        for spec in specs
    ]
    values = filled(unknown).values()
    assert values["one"] is None and values["many"] is None  # a key that names nothing is skipped, not shown as unknown


def test_defaults_become_the_baseline_so_a_new_item_must_save_values_not_changed_values(session, qtbot, rtl_app):
    type_id = make_type(session)
    make_field(session, type_id, "number", "כמות", key="qty", default=4)
    make_field(session, type_id, "text", "הערה", key="note")
    form = MetadataForm()
    qtbot.addWidget(form)
    form.set_fields(load_form_specs(session.conn, type_id))
    form.apply_defaults()
    assert form.values() == {"qty": 4.0, "note": None}
    assert form.changed_values() == {}  # documented: the defaults are the baseline
    form.editor("note").set_value("חדש")
    assert form.changed_values() == {"note": "חדש"}
    task = make_task(session, type_id)
    wt.set_values(session, "task", task, form.values())  # what a host creating an item saves
    assert wt.get_values(session.conn, "task", task) == {
        spec.id: value for spec in wt.describe_fields(session.conn, type_id) if (value := {"qty": 4, "note": "חדש"}[spec.key])
    }


def test_validate_refuses_an_archived_or_unknown_reference_that_the_user_has_just_chosen(session, qtbot, rtl_app):
    type_id = make_type(session)
    one, ids = make_choice_field(session, type_id, ("אלף", "בית"), label="בחירה", key="one")
    many, many_ids = make_choice_field(session, type_id, ("רגיל", "מהיר"), multi=True, label="רבות", key="many")
    wt.archive_choice(session, ids[1])
    wt.archive_choice(session, many_ids[1])
    gone = make_person(session, "עזב", archived=True)
    make_field(session, type_id, "person", "אחראי", key="who")
    form = MetadataForm(people=people_provider(session.conn))
    qtbot.addWidget(form)
    form.set_fields(load_form_specs(session.conn, type_id))
    form.set_values({})
    form.editor("one").set_value(ids[1])  # archived: the combo can show it, the service would refuse it
    form.editor("many").set_value([many_ids[0], many_ids[1]])
    form.editor("who").set_value(gone)
    problems = dict(form.validate())
    assert problems == {
        "one": t("metaform.err_reference", field="בחירה"),
        "many": t("metaform.err_reference", field="רבות"),
        "who": t("metaform.err_reference", field="אחראי"),
    }
    task = make_task(session, type_id)
    with pytest.raises(ValidationError):  # and the service really does refuse what the form flags
        wt.set_values(session, "task", task, {"one": ids[1]})


def test_a_stored_archived_reference_is_not_flagged_until_it_changes(session, qtbot, rtl_app):
    type_id = make_type(session)
    one, ids = make_choice_field(session, type_id, ("אלף", "בית"), label="בחירה", key="one")
    many, many_ids = make_choice_field(session, type_id, ("רגיל", "מהיר"), multi=True, label="רבות", key="many")
    person = make_person(session, "ותיק")
    make_field(session, type_id, "person", "אחראי", key="who")
    task = make_task(session, type_id)
    wt.set_values(session, "task", task, {"one": ids[1], "many": [many_ids[0], many_ids[1]], "who": person})
    wt.archive_choice(session, ids[1])
    wt.archive_choice(session, many_ids[1])
    people_service.archive_person(session, person)
    specs = load_form_specs(session.conn, type_id)
    form = MetadataForm(people=people_provider(session.conn))
    qtbot.addWidget(form)
    form.set_fields(specs)
    form.set_values(by_key(specs, wt.get_values(session.conn, "task", task)))
    assert form.validate() == []  # what is stored stays valid ...
    form.editor("many").set_value([many_ids[0]])  # ... dropping one is fine ...
    assert form.validate() == []
    form.editor("many").set_value([many_ids[0], many_ids[1]])  # ... and putting it back is the stored value again
    assert form.validate() == []
    form.editor("one").set_value(None)
    form.editor("one").set_value(ids[0])  # a live option replaces it
    assert form.validate() == []


@pytest.mark.parametrize("bad", [2**63, 2**70, 10**30, 0, -3, True, False, 1.5, "7"])
def test_an_id_the_database_could_not_hold_is_ignored_instead_of_crashing(env, bad):
    for key in (env.one_key, env.many_key, "who"):
        env.form.set_values({key: bad if key != env.many_key else [bad]})
    assert env.form.values()[env.one_key] is None and env.form.values()["who"] is None
    assert env.form.values()[env.many_key] is None


def test_the_largest_database_id_is_still_shown_as_an_unknown_option(env):
    env.form.set_values({env.one_key: wt.DB_INT_MAX})
    assert env.form.values()[env.one_key] == wt.DB_INT_MAX
    assert t("metaform.choice_unknown") in env.combo_texts(env.one_key)


# ====================================================================================================== catalog


def test_every_catalog_key_used_by_the_form_exists_and_is_hebrew():
    keys: set[str] = set()
    for name in ("ui/widgets/metadata_form.py", "ui/widgets/metadata_inputs.py"):
        text = (ROOT / "researchmanager" / name).read_text(encoding="utf-8")
        keys |= set(re.findall(r'\bt\(\s*"([a-z_]+\.[a-z_0-9.]+)"', text))
    assert {"metaform.empty", "metaform.err_required", "metaform.archived_label"} <= keys
    assert {"metaform.err_reference", "metaform.date_kept_hint", "common.no_date"} <= keys
    for key in sorted(keys):
        assert has_key(key), key
        if key == "form.required_label":  # "{label} *": the shared template has nothing but the placeholder and the star
            continue
        assert re.search("[א-ת]", t(key, **{p: "x" for p in re.findall(r"\{(\w+)\}", t(key))})), key
