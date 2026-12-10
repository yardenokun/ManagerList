"""Import and export of workflow template files through the designer: the whole round trip with real temporary files,
duplicate names, malformed / hostile / oversized files, overwrite questions, missing fields and read-only sessions.

File dialogs are scripted (``ui.open_path`` / ``ui.save_path``); the files, the YAML and the services are real.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import helpers_designer as hd
import helpers_workflow as hw
import pytest
from helpers_designer import click, fill, fill_and_accept, finding_codes, tries

from researchmanager.core import workflow_defs as wd
from researchmanager.core import workflow_io
from researchmanager.core import workspace as ws
from researchmanager.i18n import t
from researchmanager.ui.editors import workflow_designer_text as txt

ui = hd.ui  # fixtures of the shared helper module (a plain assignment keeps linters quiet about re-imports)
make_designer = hd.make_designer

HEBREW = "\u05d0"  # the first Hebrew letter: a message is Hebrew when it contains one of "\u05d0".."\u05ea"


def is_hebrew(text: str) -> bool:
    return any("\u05d0" <= ch <= "\u05ea" for ch in text)


def definitions(session) -> list[str]:
    return [d.name for d in wd.list_definitions(session.conn, include_archived=True)]


@pytest.fixture
def folder(tmp_path) -> Path:
    """A folder whose name has Hebrew, spaces and characters that are special in URIs and shells."""
    path = tmp_path / "תבניות תהליכים #1 %20 &;=+"
    path.mkdir()
    return path


@pytest.fixture
def experiments(session):
    return hw.build_experiments(session, "תהליך ניסוי")


# ------------------------------------------------------------------------------------------------ export


def test_exporting_writes_a_template_file_that_reads_back_as_exactly_the_version_on_show(
    session, make_designer, ui, experiments, folder
):
    designer = make_designer(session, experiments.definition_id)
    target = folder / "ניסוי.yaml"
    ui.save_path = str(target)
    click(designer.export_button)
    assert target.is_file() and target.read_text(encoding="utf-8").startswith("format: researchmanager.workflow")
    assert workflow_io.read_template_file(target) == workflow_io.export_definition(
        session.conn, experiments.definition_id, version_id=experiments.version_id)
    assert len(ui.infos) == 1 and str(target).replace("\\", "/")[-9:] in ui.infos[0].replace("\\", "/")
    title, suggested, name_filter = ui.save_requests[0]
    assert title == t("wfd.export.dialog_title") and suggested.endswith(".yaml") and "תהליך ניסוי" in suggested
    assert ".yaml" in name_filter
    assert [p.name for p in folder.iterdir()] == ["ניסוי.yaml"]  # no temporary file is left behind


def test_the_suggested_file_name_never_contains_characters_a_file_name_cannot_have(session, make_designer, ui, folder):
    built = hw.make_linear(session, 'בדיקה: "מלאה" <1> | ב/ג\\ד?*', ("בקשה", "סגירה"))
    designer = make_designer(session, built.definition_id)
    ui.save_path = None
    click(designer.export_button)
    suggested = ui.save_requests[0][1]
    assert not any(ch in suggested for ch in '<>:"/\\|?*') and suggested.endswith(".yaml") and "בדיקה" in suggested


def test_exporting_a_published_version_found_in_the_history_exports_that_version(
    session, make_designer, ui, folder
):
    built = hw.make_linear(session, "תהליך עם שתי גרסאות", publish=True)
    wd.ensure_draft(session, built.definition_id)
    stage = wd.describe_version(session.conn, wd.draft_version(session.conn, built.definition_id).id).stages[0]
    wd.update_stage(session, stage.id, name="שם חדש בגרסה שנייה")
    wd.publish_draft(session, built.definition_id)
    designer = make_designer(session, built.definition_id)
    first = wd.list_versions(session.conn, built.definition_id)[0]
    ui.script(lambda dialog: (dialog.view.select_id(first.id), dialog.accept()))
    click(designer.history_button)
    ui.save_path = str(folder / "גרסה ראשונה.yaml")
    click(designer.export_button)
    data = workflow_io.read_template_file(ui.save_path)
    assert data["stages"][0]["name"] == "התחלה"  # the version that was on show, not the latest


def test_an_existing_file_is_replaced_only_after_the_person_says_yes(session, make_designer, ui, experiments, folder):
    designer = make_designer(session, experiments.definition_id)
    target = folder / "קיים.yaml"
    target.write_text("old", encoding="utf-8")
    ui.save_path = str(target)
    ui.answer(False)
    click(designer.export_button)
    assert target.read_text(encoding="utf-8") == "old" and len(ui.confirms) == 1 and ui.infos == []
    click(designer.export_button)  # the script answers yes by default
    assert target.read_text(encoding="utf-8").startswith("format:") and len(ui.infos) == 1


def test_cancelling_the_save_dialog_writes_nothing(session, make_designer, ui, experiments, folder):
    designer = make_designer(session, experiments.definition_id)
    ui.save_path = None
    click(designer.export_button)
    assert list(folder.iterdir()) == [] and ui.infos == [] and ui.errors == []


def test_a_file_that_cannot_be_written_is_explained_in_hebrew_and_leaves_no_partial_file(
    session, make_designer, ui, experiments, folder
):
    designer = make_designer(session, experiments.definition_id)
    ui.save_path = str(folder / "תיקייה שאינה קיימת" / "ניסוי.yaml")
    click(designer.export_button)
    assert len(ui.errors) == 1 and is_hebrew(ui.error_messages()[0]) and ui.infos == []
    assert list(folder.iterdir()) == []


def test_a_process_whose_required_field_has_an_unexportable_work_type_name_is_refused_not_written(
    session, make_designer, ui, folder
):
    built = hw.build_experiments(session, "תהליך לשם מסוכן")
    session.conn.execute("UPDATE work_type SET name = ? WHERE name LIKE 'סוג של%'", ("C:\\temp\\type",))
    designer = make_designer(session, built.definition_id)
    ui.save_path = str(folder / "x.yaml")
    click(designer.export_button)
    assert len(ui.errors) == 1 and is_hebrew(ui.error_messages()[0]) and not (folder / "x.yaml").exists()


# ------------------------------------------------------------------------------------------------ the round trip


def test_a_process_exported_and_imported_again_is_identical_and_starts_as_an_editable_draft(
    session, make_designer, ui, experiments, folder
):
    designer = make_designer(session, experiments.definition_id)
    imported, changed = [], []
    designer.imported.connect(imported.append)
    designer.changed.connect(lambda: changed.append(1))
    wd.publish_draft(session, experiments.definition_id)  # a published template: the common case
    designer.refresh()
    path = folder / "ניסוי.yaml"
    ui.save_path = str(path)
    click(designer.export_button)
    original = workflow_io.export_definition(session.conn, experiments.definition_id)
    ui.open_path = str(path)
    seen = {}

    def confirm_import(dialog):
        seen["name"] = dialog.name_edit.text()
        seen["counts"] = {key: label.text() for key, label in dialog.count_labels.items()}
        seen["warning"] = dialog.duplicate_warning.isVisibleTo(dialog)
        fill(dialog, name_edit="עותק של תהליך הניסוי")
        dialog.accept()

    ui.script(confirm_import)
    click(designer.import_button)
    assert seen["name"] == "תהליך ניסוי" and seen["warning"]  # the name is taken: the dialog says so
    assert seen["counts"] == {"wfd.import.stages": "8", "wfd.import.transitions": "15", "wfd.import.gates": "5",
                              "wfd.import.deliverables": "4", "wfd.import.steps": "8"}
    new_id = imported[0]
    assert new_id != experiments.definition_id and designer.definition_id() == new_id and changed
    assert designer.title_label.text() == "עותק של תהליך הניסוי"
    assert designer.version_status() == "draft" and designer.is_editable()
    assert wd.get_definition(session.conn, new_id).published_version_id is None  # always an unpublished draft
    again = workflow_io.export_definition(session.conn, new_id)
    assert {**again, "name": original["name"]} == original  # nothing lost, nothing added, same order
    assert not [m for m in ui.infos if t("wfd.import.missing_head") in m] and ui.errors == []  # all fields resolved
    assert len(designer.description().stages) == 8 and finding_codes(designer) == []


def test_importing_a_name_that_is_taken_adds_a_copy_marker_or_refuses_as_chosen(
    session, make_designer, ui, experiments, folder
):
    designer = make_designer(session, experiments.definition_id)
    path = folder / "ניסוי.yaml"
    workflow_io.write_template_file(path, workflow_io.export_definition(session.conn, experiments.definition_id))
    ui.open_path = str(path)
    ui.script(fill_and_accept())  # the default policy: add a marker to the name
    click(designer.import_button)
    assert designer.title_label.text() != "תהליך ניסוי" and designer.title_label.text().startswith("תהליך ניסוי")
    assert len([n for n in definitions(session) if n.startswith("תהליך ניסוי")]) == 2
    count = len(definitions(session))
    seen: list[str] = []
    ui.script(tries(seen, {"duplicate_combo": "refuse"}))
    click(designer.import_button)
    assert seen and seen[0] and len(definitions(session)) == count  # refused inline, nothing created


def test_importing_into_a_workspace_that_lacks_the_work_type_reports_every_skipped_field(
    session, make_designer, ui, experiments, make_workspace, folder
):
    path = folder / "ניסוי.yaml"
    workflow_io.write_template_file(path, workflow_io.export_definition(session.conn, experiments.definition_id))
    other = ws.open_workspace(make_workspace("מחלקה אחרת"), read_only=False, actor="בודק")
    try:
        designer = make_designer(other)
        already = definitions(other)  # the seeded workspace brings its own definitions
        ui.open_path = str(path)
        ui.script(fill_and_accept())
        click(designer.empty.action_button)  # the empty state offers the import
        assert designer.definition_id() is not None and designer.title_label.text() == "תהליך ניסוי"
        [message] = ui.infos
        assert message.splitlines()[0] == t("wfd.import.missing_head") and len(message.splitlines()) == 4
        assert all(is_hebrew(line) for line in message.splitlines())
        designer.select_stage("goal")
        designer.show_tab(txt.TAB_FIELDS)
        assert designer.fields_panel.table.rowCount() == 0  # skipped, not invented
        assert sorted(definitions(other)) == sorted([*already, "תהליך ניסוי"])
    finally:
        other.close()


def test_a_template_that_is_not_publishable_can_be_imported_as_work_in_progress_only_when_asked(
    session, make_designer, ui, folder
):
    path = folder / "חצי גמור.yaml"
    data = {"format": workflow_io.FORMAT_ID, "schema_version": 1, "name": "תהליך חצי גמור",
            "stages": [{"key": "first", "name": "ראשון", "initial": True}, {"key": "second", "name": "שני"}]}
    workflow_io.write_template_file(path, data)
    designer = make_designer(session)
    ui.open_path = str(path)
    seen = {}

    def strict_then_incomplete(dialog):
        dialog.accept()
        seen["error"] = dialog.error_label.text()
        seen["problems"] = [dialog.problem_list.item(i).text() for i in range(dialog.problem_list.count())]
        seen["visible"] = dialog.problem_list.isVisibleTo(dialog)
        fill(dialog, incomplete=True)
        dialog.accept()

    ui.script(strict_then_incomplete)
    click(designer.import_button)
    assert seen["error"] and seen["visible"] and len(seen["problems"]) >= 2
    assert all(is_hebrew(problem) for problem in seen["problems"])
    assert designer.title_label.text() == "תהליך חצי גמור" and designer.is_editable()
    assert "dead_end_stage" in finding_codes(designer) or "unreachable_stage" in finding_codes(designer)


def test_cancelling_the_file_dialog_or_the_import_dialog_creates_nothing(session, make_designer, ui, experiments, folder):
    designer = make_designer(session, experiments.definition_id)
    path = folder / "ניסוי.yaml"
    workflow_io.write_template_file(path, workflow_io.export_definition(session.conn, experiments.definition_id))
    before = definitions(session)
    ui.open_path = None
    click(designer.import_button)
    assert ui.dialogs_run == [] and definitions(session) == before
    ui.open_path = str(path)
    ui.script(lambda dialog: dialog.reject())
    click(designer.import_button)
    assert definitions(session) == before and designer.definition_id() == experiments.definition_id


# ------------------------------------------------------------------------------------------------ bad files


def hostile_files() -> dict[str, bytes]:
    return {
        "not yaml": b"::: [ unbalanced\n  - {",
        "binary": bytes(range(256)) * 8,
        "empty": b"",
        "a list": b"- one\n- two\n",
        "wrong format": b"format: other.tool\nschema_version: 1\nname: x\nstages: []\n",
        "future schema": f"format: {workflow_io.FORMAT_ID}\nschema_version: 99\nname: x\nstages: []\n".encode(),
        "unknown key": f"format: {workflow_io.FORMAT_ID}\nschema_version: 1\nname: x\nrun: rm -rf /\nstages: []\n".encode(),
        "python object": b"format: !!python/object/apply:os.system ['echo pwned']\n",
        "anchor bomb": b"a: &a [x, x, x]\nb: &b [*a, *a, *a]\nc: &c [*b, *b, *b]\nd: [*c, *c, *c]\n",
        "too deep": ("[" * 80 + "]" * 80).encode(),
        "path-like text": (f"format: {workflow_io.FORMAT_ID}\nschema_version: 1\nname: 'C:\\\\Windows\\\\x'\n"
                           "stages:\n  - {key: a, name: b}\n").encode(),
        "bidi trick": (f"format: {workflow_io.FORMAT_ID}\nschema_version: 1\nname: \"gpj.\\u202Efdp\"\n"
                       "stages:\n  - {key: a, name: b}\n").encode(),
        "oversized": b"#" + b"x" * (workflow_io.MAX_BYTES + 10),
        "two documents": f"format: {workflow_io.FORMAT_ID}\n---\nformat: x\n".encode(),
    }


@pytest.mark.parametrize("label", list(hostile_files()))
def test_a_bad_or_hostile_file_is_refused_with_a_short_hebrew_message_and_changes_nothing(
    session, make_designer, ui, folder, label
):
    path = folder / "קובץ.yaml"
    path.write_bytes(hostile_files()[label])
    designer = make_designer(session)
    ui.open_path = str(path)
    before = hw.row_counts(session.conn)
    click(designer.import_button)
    assert ui.dialogs_run == []  # it never got as far as asking for a name
    assert len(ui.errors) == 1
    message = ui.error_messages()[0]
    assert is_hebrew(message) and len(message) < 600
    for danger in ("pwned", "os.system", "rm -rf", "Windows"):
        assert danger not in message  # untrusted text is not echoed
    assert hw.row_counts(session.conn) == before and designer.definition_id() is None


@pytest.mark.parametrize("what", ["missing", "folder"])
def test_a_missing_file_or_a_folder_chosen_by_mistake_is_explained(session, make_designer, ui, folder, what):
    designer = make_designer(session)
    ui.open_path = str(folder / "אין כזה.yaml") if what == "missing" else str(folder)
    click(designer.empty.action_button)
    assert len(ui.errors) == 1 and is_hebrew(ui.error_messages()[0]) and ui.dialogs_run == []


def test_a_file_with_a_byte_order_mark_and_windows_line_endings_is_read_like_any_other(
    session, make_designer, ui, experiments, folder
):
    text = workflow_io.dump_yaml(workflow_io.export_definition(session.conn, experiments.definition_id))
    path = folder / "מחלון.yaml"
    path.write_bytes(b"\xef\xbb\xbf" + text.replace("\n", "\r\n").encode("utf-8"))
    designer = make_designer(session)
    ui.open_path = str(path)
    ui.script(fill_and_accept(name_edit="נקרא מהקובץ"))
    designer.import_from_file()
    assert designer.title_label.text() == "נקרא מהקובץ" and len(designer.description().stages) == 8


# ------------------------------------------------------------------------------------------------ read-only


def test_a_read_only_session_can_export_but_never_import_and_the_workspace_file_is_untouched(
    session, make_designer, ui, experiments, folder
):
    wd.publish_draft(session, experiments.definition_id)
    reader = ws.open_workspace(session.path, read_only=True, actor="בודק")
    try:
        designer = make_designer(reader, experiments.definition_id)
        assert not designer.import_button.isEnabled()
        assert designer.import_button.toolTip() == t("widgets.read_only_tooltip")
        before = hashlib.sha256(Path(reader.path).read_bytes()).hexdigest()
        path = folder / "לקריאה.yaml"
        ui.save_path = str(path)
        click(designer.export_button)
        assert path.is_file() and workflow_io.read_template_file(path)["name"] == "תהליך ניסוי"
        ui.open_path = str(path)
        designer.import_from_file()  # a no-op: nothing is asked, nothing is created
        assert ui.open_requests == [] and ui.dialogs_run == []
        assert hashlib.sha256(Path(reader.path).read_bytes()).hexdigest() == before
        empty = make_designer(reader)
        assert not empty.empty.action_button.isEnabled()  # the empty state's import action is off as well
    finally:
        reader.close()
