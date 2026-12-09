"""Local, validated import/export of workflow templates - no executable content.

A template is plain data (dict/list/str/int/float/bool/None) describing ONE version of a workflow: stages (with
gates, deliverables, step templates and required-field references) and transitions. It is exchanged as YAML text
(``dump_yaml`` / ``load_yaml``) but everything below works on the plain structure, so JSON would do as well.

Safety model (every point has a test in ``tests/test_workflow_io.py``)
* YAML is read with ``yaml.safe_load`` only, after an event-level pre-scan that refuses, BEFORE anything is
  constructed: documents above ``MAX_BYTES`` (2 MB), nesting above ``MAX_DEPTH``, more than ``MAX_NODES`` nodes,
  explicit tags (``!!python/...``, ``!!binary``...), anchors/aliases/merge keys (entity-expansion "bombs"),
  duplicate or non-text mapping keys and multi-document streams.
* The constructed value must consist of plain scalars only (no dates, bytes, NaN/inf, sets, tuples...).
* ``import_definition`` validates strictly: unknown keys are rejected at every level, types, enumerations, lengths,
  stage-key pattern, references between stages, limits. Strings must not contain control characters, bidi
  override/isolate characters, or look like file paths / URLs (a template never carries resources; those belong to
  the resource model). Nothing is evaluated, opened or fetched. The text rules are the builder's own
  (``workflow_defs.text_problem``): whatever the builder stores can be exported and imported again, and
  ``export_definition`` refuses (``wf_export_work_type_name``) the one thing it cannot guarantee itself - the name
  of a work type that a required-field reference carries.
* Import is atomic: any failure leaves the workspace untouched.

Errors: ``WorkflowImportError`` (a ``ValidationError``) with ``code`` in ``wf_import_*``, a machine ``reason_code``
and the JSON-path-like ``path`` of the offending value (e.g. ``stages[2].gates[0].kind``). Untrusted text is never
echoed whole: the path is cut to ``PATH_DISPLAY_MAX`` characters with control characters replaced, the technical
``detail`` to ``DETAIL_MAX``, so the message of a hostile file stays short.

Duplicate names: ``on_duplicate="suffix"`` (default) appends the catalog pattern ("<name> (copy)", "<name> (copy 2)"),
``"refuse"`` raises ``duplicate_name``. Imported definitions are always NEW, never builtin, and start as an
unpublished draft (``version 1``) that can be published when ``validate_draft`` is clean.
"""

from __future__ import annotations

import math
import os
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path

import yaml

from researchmanager.core import store
from researchmanager.core import workflow_defs as wd
from researchmanager.core.audit import new_uid
from researchmanager.core.workflow_defs_model import (
    DURATION_BASES,
    GATE_APPLIES_ON,
    GATE_KINDS,
    LIMITS,
    STAGE_KEY_RE,
    TRANSITION_KINDS,
)
from researchmanager.core.workflow_defs_text import display_text, is_blank, positive_finite
from researchmanager.core.workspace import WorkspaceSession
from researchmanager.database.connection import tx
from researchmanager.errors import RMError, ValidationError
from researchmanager.i18n import t

__all__ = [
    "FORMAT_ID",
    "SCHEMA_VERSION",
    "MAX_BYTES",
    "MAX_DEPTH",
    "MAX_NODES",
    "PATH_DISPLAY_MAX",
    "DETAIL_MAX",
    "WorkflowImportError",
    "ImportResult",
    "MissingField",
    "TemplateSummary",
    "export_definition",
    "dump_yaml",
    "load_yaml",
    "read_template_file",
    "write_template_file",
    "validate_template",
    "import_definition",
]

FORMAT_ID = "researchmanager.workflow"
SCHEMA_VERSION = 1
MAX_BYTES = 2 * 1024 * 1024
MAX_DEPTH = 10
MAX_NODES = 250_000
PATH_DISPLAY_MAX = 100  # characters of an offending path that are ever shown or stored in an error
DETAIL_MAX = 500  # characters of technical detail kept in an error (parser messages can echo the input)
ON_DUPLICATE = ("suffix", "refuse")
_NOT_REPRODUCED = object()  # never equal to any data: marks text that YAML could not read back

_NAME_MAX = wd.NAME_MAX
_TEXT_MAX = wd.TEXT_MAX
_COLOR_RE = re.compile(r"#[0-9a-fA-F]{6}")
_FIELD_KEY_RE = re.compile(r"[a-z][a-z0-9_]{1,63}")

_ROOT_KEYS = {"format": True, "schema_version": True, "name": True, "description": False, "stages": True,
              "transitions": False}
_STAGE_KEYS = {
    "key": True, "name": True, "description": False, "optional": False, "initial": False, "terminal": False,
    "duration_days": False, "duration_basis": False, "owner": False, "reviewer": False, "entry_criteria": False,
    "exit_criteria": False, "require_steps_done": False, "color": False, "required_fields": False,
    "gates": False, "deliverables": False, "steps": False,
}
_FIELD_REF_KEYS = {"work_type": True, "key": True}
_GATE_KEYS = {"name": True, "kind": True, "applies_on": False, "description": False, "allow_override": False,
              "approver": False}
_DELIVERABLE_KEYS = {"name": True, "description": False, "required": False}
_STEP_KEYS = {"name": True, "description": False, "weight": False}
_TRANSITION_KEYS = {"from": True, "to": True, "kind": True, "label": False, "requires_reason": False}


# ------------------------------------------------------------------------------------------------ errors


class WorkflowImportError(ValidationError):
    """A template could not be read or did not validate. Nothing was written."""

    def __init__(self, code: str, reason_code: str, *, path: str = "$", detail: str = "", **params: object) -> None:
        self.reason_code = reason_code
        self.path = display_text(path, PATH_DISPLAY_MAX)  # keys come from the file: bounded, single line
        super().__init__(
            code,
            detail=(detail or f"{self.path}: {reason_code}")[:DETAIL_MAX],
            path=self.path,
            reason=t(f"wfdef.import.reason.{reason_code}"),
            **params,
        )


def _schema(reason: str, path: str) -> WorkflowImportError:
    return WorkflowImportError("wf_import_schema", reason, path=path)


def _unsafe(reason: str, path: str) -> WorkflowImportError:
    return WorkflowImportError("wf_import_unsafe", reason, path=path)


def _child(path: str, key: object) -> str:
    return f"{path}[{key}]" if isinstance(key, int) else (f"{path}.{key}" if path != "$" else str(key))


# ------------------------------------------------------------------------------------------------ yaml text


def _plain_violation(data: object) -> tuple[str, str] | None:
    """First (path, reason) at which ``data`` is not plain JSON/YAML-safe data, else None.

    Iterative (no recursion limit issues); also enforces the nesting (collections only) and node caps.
    """
    stack: list[tuple[object, str, int]] = [(data, "$", 1)]
    nodes = 0
    while stack:
        value, path, depth = stack.pop()
        nodes += 1
        if nodes > MAX_NODES:
            return path, "nodes"
        if type(value) is dict:
            if depth > MAX_DEPTH:
                return path, "depth"
            for key, item in value.items():
                if type(key) is not str:
                    return path, "complex_key"
                stack.append((item, _child(path, key), depth + 1))
        elif type(value) is list:
            if depth > MAX_DEPTH:
                return path, "depth"
            stack.extend((item, _child(path, i), depth + 1) for i, item in enumerate(value))
        elif not (
            value is None
            or type(value) in (str, bool, int)
            or (type(value) is float and math.isfinite(value))
        ):
            return path, "scalar"
    return None


def dump_yaml(data: object) -> str:
    """YAML text for plain data (``yaml.safe_dump`` only). Raises ``invalid_value`` for anything not plain.

    The text is read back with ``load_yaml`` before it is returned: data that cannot be imported again exactly
    (a NEL control character that turns into a space, a lone surrogate the parser refuses) is refused instead of
    being silently altered.
    """
    if _plain_violation(data) is not None:
        raise ValidationError("invalid_value", field="data", detail="only plain data can be exported")
    text = yaml.safe_dump(data, allow_unicode=True, sort_keys=False, default_flow_style=False, width=120)
    if len(text.encode("utf-8")) > MAX_BYTES:
        raise ValidationError("wf_import_too_large", detail="exported text exceeds the size cap")
    try:
        reproduced = load_yaml(text)
    except WorkflowImportError:
        reproduced = _NOT_REPRODUCED
    if reproduced != data:
        raise ValidationError("invalid_value", field="data", detail="data does not survive a YAML round trip")
    return text


def _decode(source: str | bytes) -> str:
    if isinstance(source, str):
        if len(source) > MAX_BYTES:
            raise WorkflowImportError("wf_import_too_large", "size")
        try:
            size = len(source.encode("utf-8"))
        except UnicodeEncodeError as exc:
            raise WorkflowImportError("wf_import_unreadable", "encoding", detail=str(exc)) from exc
        if size > MAX_BYTES:
            raise WorkflowImportError("wf_import_too_large", "size")
        return source.lstrip("\ufeff")
    if not isinstance(source, (bytes, bytearray)):
        raise WorkflowImportError("wf_import_unreadable", "syntax", detail="text or bytes expected")
    if len(source) > MAX_BYTES:
        raise WorkflowImportError("wf_import_too_large", "size")
    try:
        return bytes(source).decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise WorkflowImportError("wf_import_unreadable", "encoding", detail=str(exc)) from exc


@dataclass
class _Frame:
    is_map: bool
    path: str
    keys: set[str]
    expect_key: bool = True
    last_key: str = ""
    index: int = 0


def _node_path(stack: list[_Frame], event: yaml.Event) -> str:
    """Path of the node that ``event`` starts (key nodes are reported as ``parent.key``)."""
    if not stack:
        return "$"
    parent = stack[-1]
    if parent.is_map:
        if parent.expect_key:
            return _child(parent.path, getattr(event, "value", "?"))
        return _child(parent.path, parent.last_key)
    return _child(parent.path, parent.index)


def _account(stack: list[_Frame], event: yaml.Event, path: str) -> None:
    """Register a node inside its parent: key bookkeeping, duplicate / complex-key / merge-key rejection."""
    if not stack:
        return
    parent = stack[-1]
    if not parent.is_map:
        parent.index += 1
        return
    if parent.expect_key:
        if not isinstance(event, yaml.ScalarEvent):
            raise _unsafe("complex_key", path)
        if event.value == "<<" and event.implicit[0]:
            raise _unsafe("alias", path)
        if event.value in parent.keys:
            raise _schema("duplicate_key", path)
        parent.keys.add(event.value)
        parent.last_key = event.value
    parent.expect_key = not parent.expect_key


def _scan_events(text: str) -> None:
    """Refuse dangerous or oversized YAML from the event stream, before any object is built."""
    loader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
    stack: list[_Frame] = []
    nodes = documents = 0
    try:
        for event in yaml.parse(text, Loader=loader):
            if isinstance(event, yaml.DocumentStartEvent):
                documents += 1
                if documents > 1:
                    raise WorkflowImportError("wf_import_unreadable", "multiple_documents")
                continue
            if isinstance(event, (yaml.MappingEndEvent, yaml.SequenceEndEvent)):
                stack.pop()
                continue
            if not isinstance(event, (yaml.ScalarEvent, yaml.MappingStartEvent, yaml.SequenceStartEvent, yaml.AliasEvent)):
                continue
            nodes += 1
            path = _node_path(stack, event)
            if nodes > MAX_NODES:
                raise WorkflowImportError("wf_import_too_complex", "nodes", path=path)
            if isinstance(event, yaml.AliasEvent) or getattr(event, "anchor", None) is not None:
                raise _unsafe("alias", path)
            if getattr(event, "tag", None) is not None:
                raise _unsafe("tag", path)
            _account(stack, event, path)
            if isinstance(event, (yaml.MappingStartEvent, yaml.SequenceStartEvent)):
                if len(stack) >= MAX_DEPTH:
                    raise WorkflowImportError("wf_import_too_complex", "depth", path=path)
                stack.append(_Frame(isinstance(event, yaml.MappingStartEvent), path, set()))
    except yaml.YAMLError as exc:
        raise WorkflowImportError("wf_import_unreadable", "syntax", detail=str(exc)) from exc
    if nodes == 0:
        raise WorkflowImportError("wf_import_unreadable", "empty_document")


def load_yaml(source: str | bytes) -> object:
    """Parse template text (str or UTF-8 bytes) into plain data, refusing anything unsafe (see module docstring)."""
    text = _decode(source)
    _scan_events(text)
    try:
        data = yaml.safe_load(text)
    except (yaml.YAMLError, ValueError, OverflowError) as exc:  # e.g. 2020-13-45 raises ValueError
        raise WorkflowImportError("wf_import_unreadable", "syntax", detail=str(exc)) from exc
    except RecursionError as exc:
        raise WorkflowImportError("wf_import_too_complex", "depth") from exc
    violation = _plain_violation(data)
    if violation is not None:
        path, reason = violation
        code = "wf_import_too_complex" if reason in ("depth", "nodes") else "wf_import_unsafe"
        raise WorkflowImportError(code, reason, path=path)
    return data


def _os_error(exc: OSError) -> RMError:
    if isinstance(exc, FileNotFoundError):
        return RMError("not_found", detail=str(exc))
    if isinstance(exc, PermissionError):
        return RMError("access_denied", detail=str(exc))
    return RMError("io", detail=str(exc))


def read_template_file(path: str | os.PathLike[str]) -> object:
    """Read and parse a template file the user chose explicitly. At most ``MAX_BYTES`` + 1 bytes are read."""
    try:
        with open(path, "rb") as handle:
            raw = handle.read(MAX_BYTES + 1)
    except OSError as exc:
        raise _os_error(exc) from exc
    return load_yaml(raw)


def write_template_file(path: str | os.PathLike[str], data: object) -> None:
    """Write ``dump_yaml(data)`` to ``path`` via a temporary file in the same folder (never a half-written file)."""
    text = dump_yaml(data)
    target = Path(path)
    partial = target.with_name(f"{target.name}.partial-{new_uid()[:8]}")
    try:
        partial.write_text(text, encoding="utf-8", newline="\n")
        os.replace(partial, target)
    except OSError as exc:
        try:
            partial.unlink(missing_ok=True)
        except OSError:  # pragma: no cover - best effort cleanup
            pass
        raise _os_error(exc) from exc


# ------------------------------------------------------------------------------------------------ export


def _export_source(conn: sqlite3.Connection, definition_id: int, version_id: int | None) -> int:
    wd.get_definition(conn, definition_id)
    if version_id is not None:
        if wd.get_version(conn, version_id).definition_id != definition_id:
            raise ValidationError("entity_not_found", entity="workflow_version", id=version_id)
        return version_id
    published = wd.latest_published(conn, definition_id)
    if published is not None:
        return published.id
    draft = wd.draft_version(conn, definition_id)
    if draft is None:
        raise ValidationError("wf_no_draft", id=definition_id)
    return draft.id


def _reference(field: wd.RequiredFieldInfo) -> dict[str, str]:
    """A required-field reference. The work type name is the one exported text the builder does not validate (work
    types belong to another module), so it is judged here exactly as the importer would judge it: a name the
    importer would refuse (control character, path-like, too long...) cannot travel and is refused up front."""
    try:
        _string(field.work_type_name, "required_fields", required=True, max_len=_NAME_MAX)
    except WorkflowImportError as exc:
        raise ValidationError(
            "wf_export_work_type_name", name=display_text(field.work_type_name, 60), detail=exc.reason_code
        ) from exc
    return {"work_type": field.work_type_name, "key": field.field_key}


def _export_stage(stage: wd.StageInfo) -> dict[str, object]:
    return {
        "key": stage.stage_key,
        "name": stage.name,
        "description": stage.description,
        "optional": stage.is_optional,
        "initial": stage.is_initial,
        "terminal": stage.is_terminal,
        "duration_days": stage.duration_days,
        "duration_basis": stage.duration_basis,
        "owner": stage.owner_label,
        "reviewer": stage.reviewer_label,
        "entry_criteria": stage.entry_criteria,
        "exit_criteria": stage.exit_criteria,
        "require_steps_done": stage.require_steps_done,
        "color": stage.color,
        "required_fields": [_reference(f) for f in stage.required_fields],
        "gates": [
            {
                "name": g.name,
                "kind": g.kind,
                "applies_on": g.applies_on,
                "description": g.description,
                "allow_override": g.allow_override,
                "approver": g.approver_label,
            }
            for g in stage.gates
        ],
        "deliverables": [
            {"name": d.name, "description": d.description, "required": d.required} for d in stage.deliverables
        ],
        "steps": [{"name": s.name, "description": s.description, "weight": s.weight} for s in stage.step_templates],
    }


def export_definition(conn: sqlite3.Connection, definition_id: int, *, version_id: int | None = None) -> dict[str, object]:
    """Plain, JSON/YAML-safe dict of one version (default: the latest published, else the draft).

    Stable key order, ``schema_version`` included, no ids/uids/dates: the same content always exports to the same
    text, in any workspace. Required fields are references by (work type name, field key). Raises
    ``wf_export_work_type_name`` when such a reference carries a work type name the importer would refuse.
    """
    source = _export_source(conn, definition_id, version_id)
    definition = wd.get_definition(conn, definition_id)
    described = wd.describe_version(conn, source)
    return {
        "format": FORMAT_ID,
        "schema_version": SCHEMA_VERSION,
        "name": definition.name,
        "description": definition.description,
        "stages": [_export_stage(s) for s in described.stages],
        "transitions": [
            {
                "from": tr.from_key,
                "to": tr.to_key,
                "kind": tr.kind,
                "label": tr.label,
                "requires_reason": tr.requires_reason,
            }
            for tr in described.transitions
        ],
    }


# ------------------------------------------------------------------------------------------------ validation


def _mapping(value: object, path: str, keys: dict[str, bool]) -> dict[str, object]:
    if type(value) is not dict:
        raise _schema("not_mapping", path)
    for key in value:
        if key not in keys:
            raise _schema("unknown_key", _child(path, key))
    for key, required in keys.items():
        if required and key not in value:
            raise _schema("missing_key", _child(path, key))
    return value


def _sequence(value: object, path: str, limit: int) -> list[object]:
    if type(value) is not list:
        raise _schema("not_list", path)
    if len(value) > limit:
        raise _schema("too_many", path)
    return value


def _string(
    value: object, path: str, *, required: bool = False, max_len: int = _TEXT_MAX, multiline: bool = False
) -> str | None:
    """A safe, trimmed string (None allowed unless ``required``)."""
    if value is None and not required:
        return None
    if type(value) is not str:
        raise _schema("bad_type", path)
    reason = wd.text_problem(value, multiline=multiline, paths=False)
    if reason:
        raise _unsafe(reason, path)
    text = value.strip()
    if wd.looks_like_resource(text):  # judged like the builder does: on the trimmed text
        raise _unsafe("path", path)
    if len(text) > max_len:
        raise _schema("too_long", path)
    if is_blank(text):  # empty, or only invisible characters
        if required:
            raise _schema("empty", path)
        return None
    return text


def _flag(value: object, path: str, default: bool) -> bool:
    if value is None:
        return default
    if type(value) is not bool:
        raise _schema("bad_type", path)
    return value


def _enum(value: object, path: str, allowed: tuple[str, ...]) -> str:
    if type(value) is not str:
        raise _schema("bad_type", path)
    if value not in allowed:
        raise _schema("bad_value", path)
    return value


def _int(value: object, path: str, low: int, high: int) -> int | None:
    if value is None:
        return None
    if type(value) is not int:
        raise _schema("bad_type", path)
    if not low <= value <= high:
        raise _schema("bad_value", path)
    return value


def _weight(value: object, path: str) -> float | None:
    if value is None:
        return None
    if type(value) not in (int, float):
        raise _schema("bad_type", path)
    number = positive_finite(value)  # never raises, also for integers beyond the float range
    if number is None:
        raise _schema("bad_value", path)
    return number


def _color(value: object, path: str) -> str | None:
    if value is None:
        return None
    if type(value) is not str:
        raise _schema("bad_type", path)
    if not _COLOR_RE.fullmatch(value):
        raise _schema("bad_format", path)
    return value.lower()


def _text(raw: dict[str, object], key: str, path: str, *, multiline: bool = False, required: bool = False) -> str | None:
    max_len = _TEXT_MAX if multiline else _NAME_MAX
    return _string(raw.get(key), _child(path, key), required=required, max_len=max_len, multiline=multiline)


def _stage_key(value: object, path: str) -> str:
    if type(value) is not str:
        raise _schema("bad_type", path)
    if not STAGE_KEY_RE.fullmatch(value):
        raise _schema("bad_format", path)
    return value


def _field_refs(value: object, path: str) -> list[dict[str, str]]:
    refs = []
    for i, item in enumerate(_sequence(value if value is not None else [], path, LIMITS["required_fields"])):
        here = _child(path, i)
        raw = _mapping(item, here, _FIELD_REF_KEYS)
        key = raw["key"]
        if type(key) is not str:
            raise _schema("bad_type", _child(here, "key"))
        if not _FIELD_KEY_RE.fullmatch(key):
            raise _schema("bad_format", _child(here, "key"))
        refs.append({"work_type": _text(raw, "work_type", here, required=True) or "", "key": key})
    return refs


def _gates(value: object, path: str) -> list[dict[str, object]]:
    out = []
    for i, item in enumerate(_sequence(value if value is not None else [], path, LIMITS["gates"])):
        here = _child(path, i)
        raw = _mapping(item, here, _GATE_KEYS)
        out.append(
            {
                "name": _text(raw, "name", here, required=True),
                "kind": _enum(raw["kind"], _child(here, "kind"), GATE_KINDS),
                "applies_on": _enum(raw.get("applies_on", "exit"), _child(here, "applies_on"), GATE_APPLIES_ON),
                "description": _text(raw, "description", here, multiline=True),
                "allow_override": _flag(raw.get("allow_override"), _child(here, "allow_override"), False),
                "approver_label": _text(raw, "approver", here),
            }
        )
    return out


def _deliverables(value: object, path: str) -> list[dict[str, object]]:
    out = []
    for i, item in enumerate(_sequence(value if value is not None else [], path, LIMITS["deliverables"])):
        here = _child(path, i)
        raw = _mapping(item, here, _DELIVERABLE_KEYS)
        out.append(
            {
                "name": _text(raw, "name", here, required=True),
                "description": _text(raw, "description", here, multiline=True),
                "required": _flag(raw.get("required"), _child(here, "required"), True),
            }
        )
    return out


def _steps(value: object, path: str) -> list[dict[str, object]]:
    out = []
    for i, item in enumerate(_sequence(value if value is not None else [], path, LIMITS["step_templates"])):
        here = _child(path, i)
        raw = _mapping(item, here, _STEP_KEYS)
        out.append(
            {
                "name": _text(raw, "name", here, required=True),
                "description": _text(raw, "description", here, multiline=True),
                "weight": _weight(raw.get("weight"), _child(here, "weight")),
            }
        )
    return out


def _stage(item: object, path: str) -> dict[str, object]:
    raw = _mapping(item, path, _STAGE_KEYS)
    basis = raw.get("duration_basis", "calendar")
    return {
        "key": _stage_key(raw["key"], _child(path, "key")),
        "name": _text(raw, "name", path, required=True),
        "description": _text(raw, "description", path, multiline=True),
        "optional": _flag(raw.get("optional"), _child(path, "optional"), False),
        "initial": _flag(raw.get("initial"), _child(path, "initial"), False),
        "terminal": _flag(raw.get("terminal"), _child(path, "terminal"), False),
        "duration_days": _int(raw.get("duration_days"), _child(path, "duration_days"), 0, wd.MAX_DURATION_DAYS),
        "duration_basis": _enum(basis, _child(path, "duration_basis"), DURATION_BASES),
        "owner_label": _text(raw, "owner", path),
        "reviewer_label": _text(raw, "reviewer", path),
        "entry_criteria": _text(raw, "entry_criteria", path, multiline=True),
        "exit_criteria": _text(raw, "exit_criteria", path, multiline=True),
        "require_steps_done": _flag(raw.get("require_steps_done"), _child(path, "require_steps_done"), False),
        "color": _color(raw.get("color"), _child(path, "color")),
        "required_fields": _field_refs(raw.get("required_fields"), _child(path, "required_fields")),
        "gates": _gates(raw.get("gates"), _child(path, "gates")),
        "deliverables": _deliverables(raw.get("deliverables"), _child(path, "deliverables")),
        "steps": _steps(raw.get("steps"), _child(path, "steps")),
    }


def _transition(item: object, path: str, keys: set[str]) -> dict[str, object]:
    raw = _mapping(item, path, _TRANSITION_KEYS)
    ends = []
    for end in ("from", "to"):
        key = _stage_key(raw[end], _child(path, end))
        if key not in keys:
            raise _schema("unknown_stage", _child(path, end))
        ends.append(key)
    kind = _enum(raw["kind"], _child(path, "kind"), TRANSITION_KINDS)
    if ends[0] == ends[1] and kind != "rework":
        raise _schema("self_transition", path)
    return {
        "from": ends[0],
        "to": ends[1],
        "kind": kind,
        "label": _text(raw, "label", path),
        "requires_reason": _flag(raw.get("requires_reason"), _child(path, "requires_reason"), False),
    }


def _stages(value: object) -> list[dict[str, object]]:
    stages = [_stage(item, _child("stages", i)) for i, item in enumerate(_sequence(value, "stages", LIMITS["stages"]))]
    seen: set[str] = set()
    for i, stage in enumerate(stages):
        if stage["key"] in seen:
            raise _schema("duplicate_stage_key", _child(_child("stages", i), "key"))
        seen.add(str(stage["key"]))
    if sum(1 for s in stages if s["initial"]) > 1:
        raise _schema("multiple_initial", "stages")
    return stages


def _transitions(value: object, keys: set[str]) -> list[dict[str, object]]:
    items = _sequence(value if value is not None else [], "transitions", LIMITS["transitions"])
    out, seen = [], set()
    for i, item in enumerate(items):
        path = _child("transitions", i)
        transition = _transition(item, path, keys)
        triple = (transition["from"], transition["to"], transition["kind"])
        if triple in seen:
            raise _schema("duplicate_transition", path)
        seen.add(triple)
        out.append(transition)
    return out


def _check_header(data: object) -> dict[str, object]:
    raw = _mapping(data, "$", _ROOT_KEYS)
    if raw["format"] != FORMAT_ID:
        raise _schema("wrong_format", "format")
    version = raw["schema_version"]
    if type(version) is not int or version < 1:
        raise _schema("bad_value", "schema_version")
    if version > SCHEMA_VERSION:
        found = version if version < 1_000_000 else "999999+"  # a 4000-digit number is not echoed
        raise WorkflowImportError(
            "wf_import_version", "bad_value", path="schema_version", found=found, supported=SCHEMA_VERSION
        )
    return raw


def _parse_template(data: object) -> dict[str, object]:
    """Strict validation of an untrusted template; returns the normalized content (nothing is written)."""
    raw = _check_header(data)
    name = _string(raw["name"], "name", required=True, max_len=_NAME_MAX)
    description = _string(raw.get("description"), "description", max_len=_TEXT_MAX, multiline=True)
    stages = _stages(raw["stages"])
    transitions = _transitions(raw.get("transitions"), {str(s["key"]) for s in stages})
    return {"name": name, "description": description, "stages": stages, "transitions": transitions}


@dataclass(frozen=True)
class TemplateSummary:
    """What a valid template contains (for an import preview)."""

    name: str
    description: str | None
    stage_names: tuple[str, ...]
    transition_count: int
    gate_count: int
    deliverable_count: int
    step_count: int


def validate_template(data: object) -> TemplateSummary:
    """Validate a parsed template without touching the workspace; raises ``WorkflowImportError``."""
    parsed = _parse_template(data)
    stages: list[dict[str, object]] = parsed["stages"]  # type: ignore[assignment]
    return TemplateSummary(
        name=str(parsed["name"]),
        description=parsed["description"],  # type: ignore[arg-type]
        stage_names=tuple(str(s["name"]) for s in stages),
        transition_count=len(parsed["transitions"]),  # type: ignore[arg-type]
        gate_count=sum(len(s["gates"]) for s in stages),  # type: ignore[arg-type]
        deliverable_count=sum(len(s["deliverables"]) for s in stages),  # type: ignore[arg-type]
        step_count=sum(len(s["steps"]) for s in stages),  # type: ignore[arg-type]
    )


# ------------------------------------------------------------------------------------------------ import


@dataclass(frozen=True)
class MissingField:
    """A required-field reference the file made that this workspace cannot resolve (it was skipped)."""

    stage_key: str
    work_type: str
    field_key: str


@dataclass(frozen=True)
class ImportResult:
    definition_id: int
    version_id: int  # the new draft (version 1)
    name: str  # the name actually used
    renamed: bool  # True when the duplicate-name policy had to change it
    missing_fields: tuple[MissingField, ...] = ()


def _resolve_field(conn: sqlite3.Connection, work_type: str, key: str) -> int | None:
    """Live field of a live work type with this name and key, else None (archived ones are not assignable)."""
    row = conn.execute(
        "SELECT f.id FROM field_definition f JOIN work_type w ON w.id = f.work_type_id "
        "WHERE w.name_norm = ? AND f.key = ? AND f.archived_at IS NULL AND w.archived_at IS NULL",
        (store.norm(work_type), key),
    ).fetchone()
    return None if row is None else int(row["id"])


def _populate_stage(
    session: WorkspaceSession, version_id: int, stage: dict[str, object]
) -> tuple[int, list[MissingField]]:
    stage_id = wd.add_stage(
        session,
        version_id,
        str(stage["name"]),
        stage_key=str(stage["key"]),
        description=stage["description"],  # type: ignore[arg-type]
        is_optional=bool(stage["optional"]),
        is_initial=bool(stage["initial"]),
        is_terminal=bool(stage["terminal"]),
        duration_days=stage["duration_days"],  # type: ignore[arg-type]
        duration_basis=str(stage["duration_basis"]),
        owner_label=stage["owner_label"],  # type: ignore[arg-type]
        reviewer_label=stage["reviewer_label"],  # type: ignore[arg-type]
        entry_criteria=stage["entry_criteria"],  # type: ignore[arg-type]
        exit_criteria=stage["exit_criteria"],  # type: ignore[arg-type]
        require_steps_done=bool(stage["require_steps_done"]),
        color=stage["color"],  # type: ignore[arg-type]
    )
    missing: list[MissingField] = []
    for ref in stage["required_fields"]:  # type: ignore[attr-defined]
        field_id = _resolve_field(session.conn, ref["work_type"], ref["key"])
        if field_id is None:
            missing.append(MissingField(str(stage["key"]), ref["work_type"], ref["key"]))
        elif not _already_required(session.conn, stage_id, field_id):
            wd.add_required_field(session, stage_id, field_id)
    for gate in stage["gates"]:  # type: ignore[attr-defined]
        wd.add_gate(session, stage_id, **gate)
    for deliverable in stage["deliverables"]:  # type: ignore[attr-defined]
        wd.add_deliverable(session, stage_id, **deliverable)
    for step in stage["steps"]:  # type: ignore[attr-defined]
        wd.add_step_template(session, stage_id, **step)
    return stage_id, missing


def _already_required(conn: sqlite3.Connection, stage_id: int, field_id: int) -> bool:
    """True when two references in the file resolved to the same field (the second is a harmless duplicate)."""
    return (
        conn.execute(
            "SELECT 1 FROM stage_required_field WHERE stage_id = ? AND field_id = ?", (stage_id, field_id)
        ).fetchone()
        is not None
    )


def _populate(
    session: WorkspaceSession, version_id: int, parsed: dict[str, object]
) -> list[MissingField]:
    ids: dict[str, int] = {}
    missing: list[MissingField] = []
    for stage in parsed["stages"]:  # type: ignore[attr-defined]
        stage_id, stage_missing = _populate_stage(session, version_id, stage)
        ids[str(stage["key"])] = stage_id
        missing.extend(stage_missing)
    for tr in parsed["transitions"]:  # type: ignore[attr-defined]
        wd.add_transition(
            session, ids[tr["from"]], ids[tr["to"]], tr["kind"], label=tr["label"], requires_reason=tr["requires_reason"]
        )
    return missing


def import_definition(
    session: WorkspaceSession,
    data: object,
    *,
    name: str | None = None,
    on_duplicate: str = "suffix",
    require_publishable: bool = True,
) -> ImportResult:
    """Create a NEW definition (with an unpublished draft) from a template, atomically.

    ``name`` overrides the template's name. ``on_duplicate`` ("suffix" | "refuse") decides what happens when a
    live definition already has that name. With ``require_publishable`` (default) a template whose draft would not
    pass ``validate_draft`` is refused with ``DraftInvalidError``; pass False to import work in progress.
    Required-field references that this workspace cannot resolve are skipped and reported in ``missing_fields``.
    Raises ``WorkflowImportError`` for malformed templates (before anything is written).
    """
    session.require_writable()
    if on_duplicate not in ON_DUPLICATE:
        raise ValueError(f"on_duplicate must be one of {ON_DUPLICATE}")
    parsed = _parse_template(data)
    conn = session.conn
    requested = wd.clean_name(name if name is not None else parsed["name"])
    with tx(conn):
        final = wd.unique_definition_name(conn, requested) if on_duplicate == "suffix" else requested
        definition_id = wd.create_definition(session, final, parsed["description"])  # type: ignore[arg-type]
        version_id = wd.draft_version(conn, definition_id).id  # type: ignore[union-attr]
        try:
            missing = _populate(session, version_id, parsed)
        except (wd.DraftInvalidError, WorkflowImportError):
            raise
        except ValidationError as exc:  # a rule the preflight does not know: refuse cleanly, never half-import
            raise WorkflowImportError("wf_import_schema", "rejected", detail=f"{exc.code}: {exc.detail}") from exc
        if require_publishable:
            problems = wd.validate_draft(conn, version_id)
            if problems:
                raise wd.DraftInvalidError(problems)
        session.record(
            wd.KIND_DEFINITION,
            definition_id,
            wd.OP_IMPORTED,
            {"stages": (None, len(parsed["stages"])), "transitions": (None, len(parsed["transitions"]))},  # type: ignore[arg-type]
        )
    return ImportResult(definition_id, version_id, final, final != requested, tuple(missing))
