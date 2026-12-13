"""Tests of manager_ist/catalog.py: the engineering catalog is complete and consistent, and its lookups work."""

import re

import pytest

from manager_ist import catalog, db

ENGINEERING = catalog.CATALOGS[catalog.ENGINEERING]
ABBREVIATIONS = {o.abbr for e in ENGINEERING.entries for o in e.outputs if o.abbr}


def hebrew_texts():
    """Every Hebrew text of the catalog, with where it comes from."""
    for e in ENGINEERING.entries:
        yield e.code, e.name
        yield e.code, e.does
        yield e.code, e.advance
        for o in e.outputs:
            yield e.code, o.name
            if o.note:
                yield e.code, o.note
    for note in ENGINEERING.notes:
        yield note.title, note.title
        yield note.title, note.text
    for label, _ in ENGINEERING.presets:
        yield label, label
    yield "type", ENGINEERING.type_name


def test_the_guide_has_twelve_stages_in_order_and_five_cross_cutting_folders():
    stages = [e.code for e in ENGINEERING.entries if not e.folder]
    folders = [e.code for e in ENGINEERING.entries if e.folder]
    assert stages == [f"{n:02}" for n in range(1, 13)]
    assert folders == ["00", "13", "14", "15", "16"]
    assert len({e.code for e in ENGINEERING.entries}) == len(ENGINEERING.entries)


def test_every_entry_says_what_it_is_for_and_only_stages_have_documents():
    for e in ENGINEERING.entries:
        assert e.name.strip() and e.does.strip() and e.advance.strip(), e.code
        assert e.english.strip() and e.english.isascii(), e.code
        assert re.fullmatch(r"\d\d", e.code)
        if e.folder:
            assert e.outputs == ()
        else:
            assert e.outputs and all(o.name.strip() for o in e.outputs), e.code
            assert all(o.abbr == "" or (o.abbr.isascii() and o.abbr.isalpha()) for o in e.outputs), e.code


def test_the_texts_are_hebrew_with_latin_only_in_known_abbreviations():
    for where, text in hebrew_texts():
        assert re.search("[֐-׿]", text), (where, text)
        leftover = re.sub("|".join(sorted(ABBREVIATIONS, key=len, reverse=True)), "", text)
        assert not re.search("[A-Za-z]", leftover), (where, text)
        assert text == text.strip() and "  " not in text, (where, text)


def test_the_design_reviews_keep_their_english_abbreviation_in_the_name():
    names = {e.code: (e.name, e.english) for e in ENGINEERING.entries}
    assert names["06"] == ("תכן ראשוני – PDR", "Preliminary Design Review")
    assert names["07"] == ("תכן מפורט – CDR", "Critical Design Review")


def test_presets_and_notes_point_at_entries_that_exist():
    stages = {e.code for e in ENGINEERING.entries if not e.folder}
    codes = {e.code for e in ENGINEERING.entries}
    labels = [label for label, _ in ENGINEERING.presets]
    assert len(labels) == len(set(labels)) and ENGINEERING.presets[0][1] == ()  # the first one is the whole project
    for _, left_out in ENGINEERING.presets:
        assert set(left_out) <= stages  # a preset leaves out stages, never folders (they are never ticked anyway)
    for note in ENGINEERING.notes:
        assert set(note.codes) <= codes and note.text.strip()


def test_the_catalog_type_names_are_default_types():
    names = [c.type_name for c in catalog.CATALOGS.values()]
    assert len(names) == len(set(names))
    assert set(names) <= set(db.DEFAULT_TASK_TYPES)  # a new workspace has each one in its list: it offers the guide


def test_every_entry_is_found_again_from_its_reference():
    for e in ENGINEERING.entries:
        ref = catalog.reference(catalog.ENGINEERING, e)
        assert ref == f"engineering_project/{e.code}"
        assert catalog.entry(ref) is e


@pytest.mark.parametrize("ref", ["", None, "engineering_project/99", "other/01", "engineering_project", "01"])
def test_a_step_typed_by_hand_or_an_unknown_reference_has_no_entry(ref):
    assert catalog.entry(ref) is None
    assert catalog.notes(ref) == []


def test_title_and_notes_of_an_entry():
    assert catalog.title(catalog.entry("engineering_project/04")) == "04 מפרט ותוכנית עבודה"
    assert [n.title for n in catalog.notes("engineering_project/05")] == ["מתי פונים לספקים?"]
    assert [n.title for n in catalog.notes("engineering_project/13")] == ["איפה שומרים מסמכי סקר?"]
    assert catalog.notes("engineering_project/01") == []  # the general advice is shown with the whole picker
