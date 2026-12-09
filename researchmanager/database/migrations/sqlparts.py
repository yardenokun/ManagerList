"""SQL fragments shared by the work-model and workflow migrations (this module is not a migration itself).

Every helper returns plain SQL text, so the migration ``SQL`` strings (and therefore their checksums and the schema
fingerprint) stay fully deterministic. Nothing here may call an application-defined function: a file whose schema
needs ``rm_norm`` would be unreadable for any other SQLite tool.
"""

from __future__ import annotations

import re

# Every character Python's ``str.isspace()`` treats as whitespace (the services use ``str.strip()``), so "blank"
# means the same thing in the service layer and in the database. SQLite's own ``trim(x)`` removes U+0020 only, so a
# value made of tabs, newlines, no-break spaces or ideographic spaces looks non-blank to a plain ``trim``.
WHITESPACE_CODEPOINTS: tuple[int, ...] = (
    9, 10, 11, 12, 13,  # \t \n \v \f \r
    28, 29, 30, 31,  # information separators (str.isspace is True for them)
    133,  # NEL
    160,  # no-break space
    5760,  # ogham space mark
    *range(8192, 8203),  # en/em/thin/hair... spaces U+2000..U+200A
    8232, 8233,  # line / paragraph separator
    8239,  # narrow no-break space
    8287,  # medium mathematical space
    12288,  # ideographic space
)

WHITESPACE_CHARS = " " + "".join(chr(cp) for cp in WHITESPACE_CODEPOINTS)

# ' ' || char(9,10,...): the second argument of ``trim(x, ...)``.
BLANK_SET_SQL = "' '||char(" + ",".join(str(cp) for cp in WHITESPACE_CODEPOINTS) + ")"

# Non-finite and absurdly large numbers poison sums and weighted averages (SQLite stores +-Infinity but turns NaN
# into NULL). Everything the progress engine adds up must stay far below this bound.
FINITE_LIMIT = "1e15"


def nonblank(column: str) -> str:
    """Condition: the text is not empty and not made of whitespace only (any Unicode whitespace)."""
    return f"length(trim({column}, {BLANK_SET_SQL})) > 0"


def nonblank_or_null(column: str) -> str:
    return f"{column} IS NULL OR {nonblank(column)}"


def no_nul(column: str) -> str:
    """Condition: the text holds no NUL character.

    SQLite's ``json_valid``, ``GLOB`` and ``length`` read a TEXT value as a C string, so everything after an embedded
    NUL is invisible to them while Python's ``json.loads`` (the application's reader) still sees it. ``instr`` over the
    BLOB cast counts bytes, which also works for multi-byte (Hebrew) text, where comparing ``length(x)`` with
    ``length(CAST(x AS BLOB))`` (the machine-key trick) would not."""
    return f"instr(CAST({column} AS BLOB), x'00') = 0"


def json_text(column: str, *, nullable: bool = False) -> str:
    """Condition: valid JSON text with no NUL tail (see :func:`no_nul`)."""
    check = f"json_valid({column}) AND {no_nul(column)}"
    return f"{column} IS NULL OR ({check})" if nullable else check


def json_object(column: str, *, nullable: bool = False) -> str:
    """Condition: valid JSON (no NUL tail) whose top level is an object (``json_type`` raises on malformed JSON, so it
    is only evaluated for valid text)."""
    check = f"CASE WHEN json_valid({column}) AND {no_nul(column)} THEN json_type({column}) = 'object' ELSE 0 END"
    return f"{column} IS NULL OR {check}" if nullable else check


def machine_key(column: str, first_class: str = "a-z") -> str:
    """Condition: a strict machine identifier, ``[first_class][a-z0-9_]*``.

    SQLite's GLOB has no repetition operator (``*`` is "anything"), so ``'[a-z][a-z0-9_]*'`` means "a letter, one
    more identifier character, then ANYTHING". The identifier is therefore expressed as "starts with a letter" AND
    "contains no character outside the identifier alphabet". The last term rejects an embedded NUL, which would end
    the C-string GLOB sees early (``length`` also stops at the first NUL, the BLOB cast does not).
    """
    return (
        f"{column} GLOB '[{first_class}]*' AND {column} NOT GLOB '*[^a-z0-9_]*' "
        f"AND length({column}) = length(CAST({column} AS BLOB))"
    )


def finite_positive(column: str) -> str:
    return f"{column} IS NULL OR ({column} > 0 AND {column} < {FINITE_LIMIT})"


def finite_positive_any_magnitude(column: str) -> str:
    """Positive and finite (``9e999`` is SQLite's +Infinity literal), with NO upper bound below the float maximum.

    For the weight of a workflow step *template*: the definition service and the workflow import/export accept every
    finite positive float (up to ``sys.float_info.max``) and their tests pin that, so the database refuses only what
    breaks arithmetic (zero, negative, infinite)."""
    return f"{column} IS NULL OR ({column} > 0 AND {column} < 9e999)"


def finite_nonnegative(column: str) -> str:
    return f"{column} IS NULL OR ({column} >= 0 AND {column} < {FINITE_LIMIT})"


# A canonical UTC timestamp: ``2026-03-01T08:00:00.000000Z`` (what ``store.now()`` writes) or the same moment without
# the fraction (``2026-03-01T08:00:00Z``). Nothing else: no offset, no naive time, no lowercase ``z``, no blank or NUL
# tail, no variable-length fraction. Both shapes are fixed-width, so across different seconds the text order IS the
# chronological order (the history indexes are read by ``(entity_kind, entity_id, occurred_at)``). Only two stamps of
# the very same second written in different shapes can compare by text in the wrong order; the application writes the
# fractional shape only.
# ``julianday`` alone is not enough: it accepts a bare time such as '12:30', any UTC offset, hour 24, and silently rolls
# an impossible date such as 2026-02-30 over to March 2nd. The date and time are therefore checked by a ``strftime``
# round trip (an impossible or rolled-over value does not print back as itself; SQLite keeps hour 24 as it is, so
# that one is refused by its own term) and ``length(CAST(x AS BLOB))`` pins the exact width (it also rejects a NUL
# tail that ``GLOB`` cannot see).
_TS_DATETIME = "[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]"
_TS_FRACTION = "." + "[0-9]" * 6


def timestamp(column: str) -> str:
    return (
        f"(({column} GLOB '{_TS_DATETIME}Z' AND length(CAST({column} AS BLOB)) = 20) "
        f"OR ({column} GLOB '{_TS_DATETIME}{_TS_FRACTION}Z' AND length(CAST({column} AS BLOB)) = 27)) "
        f"AND strftime('%Y-%m-%dT%H:%M:%S', substr({column}, 1, 19)) IS substr({column}, 1, 19) "
        f"AND substr({column}, 12, 2) <> '24'"
    )


_RULES = {
    "nonblank": nonblank,
    "nonblank_or_null": nonblank_or_null,
    "no_nul": no_nul,
    "json_text": json_text,
    "json_text_or_null": lambda column: json_text(column, nullable=True),
    "json_object": json_object,
    "json_object_or_null": lambda column: json_object(column, nullable=True),
    "machine_key": machine_key,
    "machine_key_or_null": lambda column: f"{column} IS NULL OR ({machine_key(column)})",
    "machine_key_alnum": lambda column: machine_key(column, "a-z0-9"),
    "finite_positive": finite_positive,
    "finite_positive_any": finite_positive_any_magnitude,
    "finite_nonnegative": finite_nonnegative,
    "timestamp": timestamp,
}
_TOKEN = re.compile(r"<<(\w+) ([\w.]+)>>")


def expand(sql: str) -> str:
    """Replace ``<<rule column>>`` tokens (``<<nonblank name>>``, ``<<timestamp occurred_at>>`` ...) by the SQL of the
    rule, so the migration text stays readable while the stored schema contains plain, deterministic SQL.

    An unknown rule raises ``KeyError`` at import time (a typo must never reach a database as a CHECK that was
    silently not generated).
    """
    return _TOKEN.sub(lambda m: _RULES[m.group(1)](m.group(2)), sql)


def freeze_id(table: str) -> str:
    """Trigger: the ``id`` of a row never changes.

    Several rows name their entity by a bare integer that no foreign key can express (history, comments), the cycle
    and lock triggers identify rows by id, and ids are what every export/audit refers to, so renumbering a row would
    re-attribute history, orphan comments, re-pin a published version or retype stored values. The trigger is not
    limited to ``UPDATE OF id``: SQLite matches that column list by name, so ``SET rowid = ...`` would slip through."""
    return f"""
CREATE TRIGGER {table}_id_frozen BEFORE UPDATE ON {table}
WHEN NEW.id IS NOT OLD.id
BEGIN SELECT RAISE(ABORT, 'id_immutable'); END;"""


def append_only(table: str, message: str, *, uid: bool = False) -> str:
    """Triggers that make *table* append-only: UPDATE and DELETE are refused with *message*, and an INSERT may not
    re-use an existing id (or, with ``uid=True``, uid).

    ``INSERT OR REPLACE`` deletes the conflicting row first, and SQLite fires the DELETE trigger for that only when
    ``recursive_triggers`` is ON (``connection.connect`` turns it on). The BEFORE INSERT guard does not depend on the
    pragma, so a connection opened by another tool cannot rewrite the history either. ``NEW.id`` is -1 for an
    auto-assigned id inside a BEFORE trigger, hence the ``> 0``: the guard can only see an explicit id, which is why
    every table declares ``CHECK (id > 0)`` (a row can never be stored under id -1, 0 or below, so no stored row
    escapes the guard). A uid clash is reported like SQLite reports a plain duplicate (so an ordinary duplicate insert
    still reads as one), but it is refused for REPLACE too.

    Every conflict clause is refused here (IGNORE, upsert, REPLACE alike): a trigger cannot see the clause, and for a
    row that is append-only or locked there is no meaningful "skip" or "update in place" either.
    """
    uid_guard = (
        f"\n    SELECT RAISE(ABORT, 'UNIQUE constraint failed: {table}.uid')"
        f"\n        WHERE EXISTS (SELECT 1 FROM {table} WHERE uid = NEW.uid);"
        if uid
        else ""
    )
    return f"""
CREATE TRIGGER {table}_no_update BEFORE UPDATE ON {table}
BEGIN SELECT RAISE(ABORT, '{message}'); END;
CREATE TRIGGER {table}_no_delete BEFORE DELETE ON {table}
BEGIN SELECT RAISE(ABORT, '{message}'); END;
CREATE TRIGGER {table}_no_replace BEFORE INSERT ON {table}
BEGIN
    SELECT RAISE(ABORT, '{message}') WHERE NEW.id > 0 AND EXISTS (SELECT 1 FROM {table} WHERE id = NEW.id);{uid_guard}
END;"""
