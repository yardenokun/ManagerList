"""The organisation of a workspace: the tree of units, the users with their personal codes, the recovery key and
who sees which tasks. No Qt: plain functions over a `Repo`.

This is a VIEW filter and not security. The database file is not encrypted, so anybody who can open the workspace
folder can read every task, with a code or without one; separating units for real is what Windows permissions on the
folders of a file server do. A code only decides which tasks the program shows and who may edit this organisation.
Codes are stored as PBKDF2 hashes (never the code), so the code alone identifies the user at the login.

Rules a user can break raise `UserError` with a Hebrew message, like the repository.
"""

from __future__ import annotations

import math
import secrets
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from manager_ist import logic
from manager_ist.repo import Repo, UserError

ROLES = {"branch_head": "ראש ענף", "section_head": "ראש מדור", "team_head": "ראש צוות", "member": "חבר צוות"}
RECOVERY_SETTING = "org_recovery"  # in the setting table: the hash of the recovery key, never the key
# A login compares the code with the hash of every user, so these hashes use fewer rounds than the settings
# password (68 ms each here, several times that on an old PC): 7 ms, a few hundred ms for a unit of 50 users.
CODE_ROUNDS = 10_000
MIN_CODE_LENGTH = logic.MIN_PASSWORD_LENGTH
KEY_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no I, O, 0, 1: they look like each other
KEY_GROUPS, KEY_GROUP_LENGTH = 4, 4  # 16 characters, written in four groups with dashes
FREE_TRIES = 5  # wrong codes in a row before the login starts to wait
FIRST_WAIT = 30  # seconds; doubles with every further wrong code
LONGEST_WAIT = 3600


@dataclass(frozen=True)
class Unit:
    id: int
    parent_id: int | None
    name: str
    root_folder: str
    sort: int


@dataclass(frozen=True)
class OrgPerson:
    """A person with his place in the organisation. `role` is None for a person who is only placed in a unit (his
    tasks belong to it) or in none; a person with a role is a user, and `has_code` tells whether he can log in."""

    id: int
    name: str
    unit_id: int | None
    unit_name: str
    role: str | None
    rank: int | None
    has_code: bool

    @property
    def role_label(self) -> str:
        return ROLES.get(self.role, "")


_PERSON_QUERY = """
SELECT p.id, p.name, p.unit_id, COALESCE(u.name, ''), p.role, p.issuer_rank, p.code_hash <> ''
FROM person p LEFT JOIN org_unit u ON u.id = p.unit_id
"""


def _count(n: int, one: str, many: str) -> str:
    return one if n == 1 else f"{n} {many}"


@contextmanager
def _atomic(repo: Repo) -> Iterator[None]:
    """One all-or-nothing write; inside another one it simply belongs to that one (repo.transaction() cannot nest)."""
    if repo.conn.in_transaction:
        yield
    else:
        with repo.transaction():
            yield


# ------------------------------------------------------------------------------------------------ the tree


def list_units(repo: Repo) -> list[Unit]:
    """Every unit, the units of one parent in their order."""
    rows = repo.conn.execute("SELECT id, parent_id, name, root_folder, sort FROM org_unit ORDER BY sort, id")
    return [Unit(*row) for row in rows]


def unit_rows(items: list[Unit]) -> list[tuple[Unit, int]]:
    """The units as the tree shows them, each with its depth (0 = a top unit): a unit, then everything below it."""
    children: dict[int | None, list[Unit]] = {}
    for unit in items:
        children.setdefault(unit.parent_id, []).append(unit)
    rows: list[tuple[Unit, int]] = []

    def walk(parent_id: int | None, depth: int) -> None:
        for unit in children.get(parent_id, ()):
            rows.append((unit, depth))
            walk(unit.id, depth + 1)

    walk(None, 0)
    return rows


def descendant_ids(items: list[Unit], unit_id: int) -> set[int]:
    """The unit itself and every unit below it, at any depth."""
    found = {unit_id}
    grew = True
    while grew:
        grew = False
        for unit in items:
            if unit.parent_id in found and unit.id not in found:
                found.add(unit.id)
                grew = True
    return found


def unit_path(items: list[Unit], unit_id: int) -> str:
    """'ענף א / מדור 2 / צוות 1': the names from the top unit down to this one."""
    by_id = {unit.id: unit for unit in items}
    names = []
    unit = by_id.get(unit_id)
    while unit is not None and len(names) <= len(by_id):  # a database edited by hand may hold a loop
        names.append(unit.name)
        unit = by_id.get(unit.parent_id)
    return " / ".join(reversed(names))


def _unit_name(repo: Repo, name: str, parent_id: int | None, own_id: int | None = None) -> str:
    """The cleaned name of a unit that is to be (or stay) under `parent_id`; no two units of one parent share it."""
    name = (name or "").strip()
    if not name:
        raise UserError("שם היחידה הוא שדה חובה")
    taken = repo.conn.execute(
        "SELECT 1 FROM org_unit WHERE parent_id IS ? AND name = ? AND id IS NOT ?", (parent_id, name, own_id)
    ).fetchone()
    if taken:
        raise UserError("כבר יש יחידה בשם הזה באותו מקום בעץ")
    return name


def _next_sort(repo: Repo, parent_id: int | None) -> int:
    return repo.conn.execute(
        "SELECT COALESCE(MAX(sort), 0) + 1 FROM org_unit WHERE parent_id IS ?", (parent_id,)
    ).fetchone()[0]


def _require_unit(repo: Repo, unit_id: int | None) -> None:
    if repo.conn.execute("SELECT 1 FROM org_unit WHERE id = ?", (unit_id,)).fetchone() is None:
        raise UserError("היחידה לא נמצאה")


def add_unit(repo: Repo, name: str, parent_id: int | None = None, root_folder: str = "") -> int:
    """Adds a unit at the end of the units of `parent_id` (None: a top unit, a branch). Returns its id."""
    if parent_id is not None:
        _require_unit(repo, parent_id)
    name = _unit_name(repo, name, parent_id)
    with _atomic(repo):
        return repo.conn.execute(
            "INSERT INTO org_unit (parent_id, name, root_folder, sort) VALUES (?, ?, ?, ?)",
            (parent_id, name, root_folder.strip(), _next_sort(repo, parent_id)),
        ).lastrowid


def rename_unit(repo: Repo, unit_id: int, name: str) -> None:
    _require_unit(repo, unit_id)
    parent_id = repo.conn.execute("SELECT parent_id FROM org_unit WHERE id = ?", (unit_id,)).fetchone()[0]
    name = _unit_name(repo, name, parent_id, unit_id)
    with _atomic(repo):
        repo.conn.execute("UPDATE org_unit SET name = ? WHERE id = ?", (name, unit_id))


def set_root_folder(repo: Repo, unit_id: int, folder: str) -> None:
    """The shared folder of a unit: only the text is kept, nothing on the disk is looked at."""
    _require_unit(repo, unit_id)
    with _atomic(repo):
        repo.conn.execute("UPDATE org_unit SET root_folder = ? WHERE id = ?", (folder.strip(), unit_id))


def move_unit(repo: Repo, unit_id: int, parent_id: int | None) -> None:
    """Puts a unit, with everything below it, under another unit (None: a top unit), at the end of its units.
    A unit never goes under itself or under a unit that is below it."""
    items = list_units(repo)
    unit = next((u for u in items if u.id == unit_id), None)
    if unit is None:
        raise UserError("היחידה לא נמצאה")
    if parent_id is not None:
        _require_unit(repo, parent_id)
        if parent_id in descendant_ids(items, unit_id):
            raise UserError("אי אפשר להעביר יחידה אל עצמה או אל יחידה שתחתיה")
    if parent_id == unit.parent_id:
        return
    _unit_name(repo, unit.name, parent_id, unit_id)
    with _atomic(repo):
        repo.conn.execute(
            "UPDATE org_unit SET parent_id = ?, sort = ? WHERE id = ?",
            (parent_id, _next_sort(repo, parent_id), unit_id),
        )


def check_unit_removable(repo: Repo, unit_id: int) -> None:
    """Raises the refusal of delete_unit (with the counts) when the unit has units under it or people in it."""
    _require_unit(repo, unit_id)
    below = repo.conn.execute("SELECT COUNT(*) FROM org_unit WHERE parent_id = ?", (unit_id,)).fetchone()[0]
    inside = repo.conn.execute("SELECT COUNT(*) FROM person WHERE unit_id = ?", (unit_id,)).fetchone()[0]
    if below or inside:
        found = [
            *([_count(below, "יחידת משנה אחת", "יחידות משנה")] if below else []),
            *([_count(inside, "אדם אחד", "אנשים")] if inside else []),
        ]
        joined = found[0] + (f" ו{'־' if found[1][0].isdigit() else ''}{found[1]}" if len(found) == 2 else "")
        raise UserError(f"אי אפשר להסיר את היחידה: יש בה {joined}. יש להעביר או להסיר אותם קודם")


def delete_unit(repo: Repo, unit_id: int) -> None:
    """Removes a unit that has no unit under it and nobody in it (people are never removed with it)."""
    check_unit_removable(repo, unit_id)
    with _atomic(repo):
        repo.conn.execute("DELETE FROM org_unit WHERE id = ?", (unit_id,))


# ------------------------------------------------------------------------------------------------ people and users


def _person(row) -> OrgPerson:
    return OrgPerson(*row[:6], bool(row[6]))


def list_people(repo: Repo) -> list[OrgPerson]:
    """The people who are not archived with their place, alphabetically (Hebrew final letters folded)."""
    found = [_person(row) for row in repo.conn.execute(f"{_PERSON_QUERY} WHERE p.archived = 0")]
    return sorted(found, key=lambda p: (logic.norm(p.name), p.id))


def get_person(repo: Repo, person_id: int) -> OrgPerson | None:
    row = repo.conn.execute(f"{_PERSON_QUERY} WHERE p.id = ?", (person_id,)).fetchone()
    return _person(row) if row else None


def login_required(repo: Repo) -> bool:
    """True when somebody has a code: the workspace then asks for one when it is opened."""
    return repo.conn.execute("SELECT 1 FROM person WHERE code_hash <> '' LIMIT 1").fetchone() is not None


def can_edit(repo: Repo, user: OrgPerson | None) -> bool:
    """Who may edit the units and the users: anybody while nobody has a code (the first set-up), then only a
    branch head who is logged in."""
    return not login_required(repo) or (user is not None and user.role == "branch_head")


def _keep_a_branch_head(repo: Repo) -> None:
    """While anybody has a code, some branch head must have one: nobody else may edit the organisation."""
    if login_required(repo) and not repo.conn.execute(
        "SELECT 1 FROM person WHERE role = 'branch_head' AND code_hash <> '' LIMIT 1"
    ).fetchone():
        raise UserError("חייב להישאר ראש ענף עם קוד כניסה. הקוד הראשון חייב להיות של ראש ענף")


def _forget_the_key_when_no_codes(repo: Repo) -> None:
    if not login_required(repo):
        repo.conn.execute("DELETE FROM setting WHERE key = ?", (RECOVERY_SETTING,))


def assign(repo: Repo, person_id: int, unit_id: int | None, role: str | None) -> None:
    """Puts a person in a unit with a role (a user), in a unit with no role (his tasks belong to the unit), or
    nowhere. A role needs a unit, and a person left with no role loses his code. The person is never removed."""
    person = get_person(repo, person_id)
    if person is None:
        raise UserError("האדם לא נמצא")
    if role is not None and role not in ROLES:
        raise UserError("התפקיד אינו תקין")
    if role is not None and unit_id is None:
        raise UserError("תפקיד דורש יחידה")
    if unit_id is not None:
        _require_unit(repo, unit_id)
        if repo.conn.execute("SELECT archived FROM person WHERE id = ?", (person_id,)).fetchone()[0]:
            raise UserError("האדם בארכיון. יש לשחזר אותו קודם מרשימת האנשים")
    with _atomic(repo):
        repo.conn.execute(
            "UPDATE person SET unit_id = ?, role = ?, code_hash = CASE WHEN ? IS NULL THEN '' ELSE code_hash END "
            "WHERE id = ?",
            (unit_id, role, role, person_id),
        )
        _keep_a_branch_head(repo)
        _forget_the_key_when_no_codes(repo)


def remove_user(repo: Repo, person_id: int) -> None:
    """Clears the unit, the role and the code of a person. The person and his tasks stay."""
    assign(repo, person_id, None, None)


# ------------------------------------------------------------------------------------------------ codes


def _code(code: str) -> str:
    code = (code or "").strip()
    if len(code) < MIN_CODE_LENGTH:
        raise UserError(f"הקוד חייב להכיל לפחות {MIN_CODE_LENGTH} תווים")
    return code


def set_code(repo: Repo, person_id: int, code: str) -> str | None:
    """Sets the personal code of a user (spaces at its ends do not count). Every user has a different code: one
    that another user already has is refused, without saying whose. The first code of the workspace must be a branch
    head's. Returns the recovery key when this made the first code (shown once, never kept), else None."""
    code = _code(code)
    person = get_person(repo, person_id)
    if person is None or person.role is None:
        raise UserError("יש להגדיר לאדם יחידה ותפקיד לפני הגדרת קוד")
    others = repo.conn.execute("SELECT code_hash FROM person WHERE code_hash <> '' AND id <> ?", (person_id,))
    if any(logic.check_password(code, stored) for (stored,) in others):
        raise UserError("הקוד הזה כבר בשימוש. יש לבחור קוד אחר")
    first = not login_required(repo)
    with _atomic(repo):
        repo.conn.execute(
            "UPDATE person SET code_hash = ? WHERE id = ?", (logic.hash_password(code, CODE_ROUNDS), person_id)
        )
        _keep_a_branch_head(repo)
        return _new_recovery_key(repo) if first else None


def first_setup(repo: Repo, person_name: str, unit_name: str, code: str) -> tuple[int, str]:
    """The first branch head, all or nothing: the person (added when no one of that name exists), a top unit of
    the given name, his role and his code. Returns the person's id and the recovery key. Only while nobody has a
    code."""
    if login_required(repo):
        raise UserError("כבר הוגדרו משתמשים עם קוד")
    _code(code)
    with _atomic(repo):
        found = repo.conn.execute("SELECT id FROM person WHERE name = ?", (person_name.strip(),)).fetchone()
        person_id = found[0] if found else repo.add_person(person_name)
        assign(repo, person_id, add_unit(repo, unit_name), "branch_head")
        return person_id, set_code(repo, person_id, code)


def find_user_by_code(repo: Repo, code: str) -> OrgPerson | None:
    """The user who has this code (it identifies him), or None."""
    code = (code or "").strip()
    for person_id, stored in repo.conn.execute("SELECT id, code_hash FROM person WHERE code_hash <> ''").fetchall():
        if logic.check_password(code, stored):
            return get_person(repo, person_id)
    return None


# ------------------------------------------------------------------------------------------------ recovery


def _plain_key(key: str) -> str:
    return (key or "").upper().replace("-", "").replace(" ", "")


def _new_recovery_key(repo: Repo) -> str:
    """A new recovery key: only its hash is stored, replacing an older key."""
    key = "-".join(
        "".join(secrets.choice(KEY_ALPHABET) for _ in range(KEY_GROUP_LENGTH)) for _ in range(KEY_GROUPS)
    )
    repo.set_setting(RECOVERY_SETTING, logic.hash_password(_plain_key(key)))
    return key


def recovery_key_ok(repo: Repo, key: str) -> bool:
    """True when `key` is the recovery key (letter case, dashes and spaces do not matter)."""
    stored = repo.get_setting(RECOVERY_SETTING)
    return bool(stored) and logic.check_password(_plain_key(key), stored)


def branch_heads(repo: Repo) -> list[OrgPerson]:
    return [p for p in list_people(repo) if p.role == "branch_head"]


def recover_code(repo: Repo, key: str, person_id: int, new_code: str) -> None:
    """With the recovery key, sets a new code for a branch head (who forgot his)."""
    if not recovery_key_ok(repo, key):
        raise UserError("מפתח השחזור שגוי")
    person = get_person(repo, person_id)
    if person is None or person.role != "branch_head":
        raise UserError("אפשר להגדיר קוד חדש רק לראש ענף")
    set_code(repo, person_id, new_code)


class Lockout:
    """The wrong codes typed in a row, in memory only (a new start of the program forgets them). After
    FREE_TRIES the login waits FIRST_WAIT seconds, and twice as long for each further wrong code."""

    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self._clock = clock
        self._wrong = 0
        self._until = 0.0

    def wait_left(self) -> int:
        """Whole seconds before another code may be tried (0: now)."""
        return max(0, math.ceil(self._until - self._clock()))

    def failed(self) -> None:
        self._wrong += 1
        if self._wrong >= FREE_TRIES:
            wait = min(FIRST_WAIT * 2 ** (self._wrong - FREE_TRIES), LONGEST_WAIT)
            self._until = self._clock() + wait

    def succeeded(self) -> None:
        self._wrong, self._until = 0, 0.0


LOGIN_LOCKOUT = Lockout()  # one for the whole program: closing the workspace and opening it again does not reset it


# ------------------------------------------------------------------------------------------------ who sees what


def visible_unit_ids(items: list[Unit], user: OrgPerson) -> set[int]:
    """The units whose tasks a user sees because of his place: a member his own unit, a head his unit and
    every unit below it."""
    if user.unit_id is None:
        return set()
    return {user.unit_id} if user.role == "member" else descendant_ids(items, user.unit_id)


def task_unit(task: logic.TaskRow, unit_of: dict[int, int]) -> int | None:
    """The unit a task belongs to: that of the person responsible for it, or when he has none (or nobody is
    responsible) that of the person who entered it; None when neither has a unit. `unit_of`: person id -> unit id."""
    for person_id in (task.responsible_id, task.enterer_id):
        if person_id in unit_of:
            return unit_of[person_id]
    return None


def visible_tasks(repo: Repo, rows: list[logic.TaskRow], user: OrgPerson | None) -> list[logic.TaskRow]:
    """The rows a logged-in user may see (None, a user who was removed meanwhile: none).

    He always sees a task in which he is the responsible person, an additional participant, the issuer or the
    person who entered it. Besides, he sees the tasks of the units his place gives him (see `visible_unit_ids`); a
    task that belongs to no unit is seen by the branch heads."""
    if user is None:
        return []
    unit_of = dict(repo.conn.execute("SELECT id, unit_id FROM person WHERE unit_id IS NOT NULL"))
    seen = visible_unit_ids(list_units(repo), user)
    mine = {task_id for task_id, who in repo.task_participants().items() if user.id in who}
    shown = []
    for row in rows:
        unit = task_unit(row, unit_of)
        if (
            user.id in (row.responsible_id, row.issuer_id, row.enterer_id)
            or row.id in mine
            or (unit in seen if unit is not None else user.role == "branch_head")
        ):
            shown.append(row)
    return shown


def sees_everything(repo: Repo, user: OrgPerson | None) -> bool:
    """True when nobody is logged in, or the user is the branch head of the only top unit (that is the whole
    tree, and the tasks that belong to no unit are his too). What is written for everybody (the workspace
    workbook) is refreshed by such a user only."""
    if user is None:
        return True
    if user.role != "branch_head":
        return False
    tops = [unit.id for unit in list_units(repo) if unit.parent_id is None]
    return tops == [user.unit_id]
