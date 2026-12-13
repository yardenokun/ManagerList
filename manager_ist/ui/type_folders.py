"""The folders of the default steps of a task type: which steps of a task ask for one, and the question.

A default step of a task type (settings, "שלבי ברירת מחדל") may have a folder name and formats (files and folders of
the formats library). A step made from it carries `type_step_id`. When the task has a folder, the user is asked once
whether to make the folders of those steps inside it, with their formats; he may change the names first. Making them
(the preview, folders.create, linking each folder to its step) is the flow of TaskDialog that the numbered folders of
the checkbox share. Nothing here touches the disk: whether a step is linked to its folder is read from its stored
documents.
"""

from __future__ import annotations

import ntpath

from manager_ist import folders, logic
from manager_ist.ui import widgets

LISTED = 8  # how many folders the question lists; the rest is "ועוד N"


def folder_name(row: dict) -> str:
    """The name of the folder that the default step `row` (of `repo.type_step_rows`) offers, as it will be made."""
    return logic.safe_folder_name(folders.type_step_folder(row), 60) or "שלב"


def owners(steps: list[dict], rows: dict[int, dict]) -> list[tuple[int, dict]]:
    """(index in `steps`, default step) of every step of the task made from a default step that has a folder name or
    formats. `rows` holds the default steps by id. These steps ask for their own folder (see `folders.plan`)."""
    found = []
    for index, step in enumerate(steps):
        row = rows.get(step.get("type_step_id"))
        if row is not None and step.get("kind", "step") == "step" and folders.type_step_folder(row):
            found.append((index, row))
    return found


def linked_folder(documents: list[str], row: dict, task_folder: str) -> str:
    """The folder of a step inside the folder of its task, when the step is linked to it already: the document of the
    step that lies directly in `task_folder` and has the name `row` offers. "" when there is none. Only stored paths
    are compared, nothing is looked up."""
    parent = ntpath.normcase(ntpath.normpath(task_folder.strip())) if task_folder.strip() else ""
    for document in documents:
        path = ntpath.normpath(document.strip())
        if parent and ntpath.normcase(ntpath.dirname(path)) == parent:
            if ntpath.normcase(ntpath.basename(path)) == ntpath.normcase(folder_name(row)):
                return path
    return ""


def candidates(steps: list[dict], rows: dict[int, dict], task_folder: str) -> list[tuple[int, dict]]:
    """The `owners` whose folder is not linked yet: the steps the user is asked about."""
    return [
        (index, row) for index, row in owners(steps, rows)
        if not linked_folder(steps[index].get("documents") or [], row, task_folder)
    ]  # fmt: skip


def _question(picks: list[tuple[int, dict]], names: list[str]) -> str:
    one = len(picks) == 1
    head = "ליצור תיקייה בנושא זה עם הפורמטים והדוגמאות המוכנים?" if one else (
        "ליצור תיקיות בנושאים האלה עם הפורמטים והדוגמאות המוכנים?"
    )
    lines = [f'• {row["title"]}  ←  {widgets.ltr(name)}' for (_index, row), name in zip(picks, names, strict=True)]
    if len(lines) > LISTED:
        lines[LISTED:] = [f"ועוד {len(lines) - LISTED}"]
    return "\n".join([head, "", *lines, "", "לפני היצירה תוצג תצוגה מקדימה, ואפשר לוותר."])


def ask(parent, picks: list[tuple[int, dict]]) -> list[dict] | None:
    """Asks whether to make the folders of `picks` ((index in the steps, default step)); the name of each folder can
    be changed first (the question is then asked again with the new names). Returns the steps for
    `folders.plan_type_steps` ({"folder", "formats"}, in the order of `picks`), or None for "not now" (also Esc)."""
    names = [folder_name(row) for _index, row in picks]
    rename = "שינוי שם התיקייה..." if len(picks) == 1 else "שינוי שמות התיקיות..."
    while True:
        answer = widgets.choose(parent, _question(picks, names), ["תצוגה מקדימה", rename, "לא עכשיו"], default=0)
        if answer == 1:
            for number, (_index, row) in enumerate(picks):
                typed = widgets.ask_text(parent, "שם התיקייה", f'שם התיקייה של השלב "{row["title"]}":', names[number])
                names[number] = (logic.safe_folder_name(typed, 60) if typed else "") or names[number]
        elif answer == 0:
            return [
                {"folder": name, "formats": [f["rel_path"] for f in row["formats"]]}
                for (_index, row), name in zip(picks, names, strict=True)
            ]
        else:
            return None
