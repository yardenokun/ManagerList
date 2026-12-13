"""Tests of manager_ist/org.py: the tree of units, users and codes, the recovery key, the login lockout and who sees
which tasks. Fictional data only."""

import re
import sqlite3

import pytest

from manager_ist import logic, org
from manager_ist.repo import UserError

TODAY = logic.parse_date("2026-12-13")


@pytest.fixture
def repo(ws):
    return ws.repo


def errors(call, *args, **kwargs) -> str:
    """The Hebrew message of the UserError that the call must raise."""
    with pytest.raises(UserError) as error:
        call(*args, **kwargs)
    assert re.search("[\u0590-\u05ff]", str(error.value)), f"not Hebrew: {error.value!r}"
    return str(error.value)


def person(repo, name, unit_id=None, role=None) -> int:
    person_id = repo.add_person(name)
    if unit_id is not None:
        org.assign(repo, person_id, unit_id, role)
    return person_id


class Tree:
    """ענף א -> (מדור 1 -> צוות 1א), מדור 2; one head of each kind and a member of each team or section."""

    def __init__(self, repo):
        self.repo = repo
        self.branch = org.add_unit(repo, "ענף א")
        self.s1 = org.add_unit(repo, "מדור 1", self.branch)
        self.s2 = org.add_unit(repo, "מדור 2", self.branch)
        self.t1 = org.add_unit(repo, "צוות 1א", self.s1)
        self.head = person(repo, "דנה כהן", self.branch, "branch_head")
        self.s1_head = person(repo, "יואב לוי", self.s1, "section_head")
        self.s2_head = person(repo, "מיכל בר", self.s2, "section_head")
        self.t1_head = person(repo, "נועה גל", self.t1, "team_head")
        self.s1_member = person(repo, "אורי דן", self.s1, "member")
        self.t1_member = person(repo, "רן שחר", self.t1, "member")
        self.s2_member = person(repo, "טל אבני", self.s2, "member")
        self.outsider = person(repo, "אדם בלי יחידה")  # in no unit

    def task(self, title, **fields) -> int:
        participants = fields.pop("participants", [])
        return self.repo.save_task({"title": title, **fields}, participants, [])

    def seen_by(self, person_id) -> set[str]:
        rows = self.repo.all_tasks(TODAY)
        user = org.get_person(self.repo, person_id)
        return {row.title for row in org.visible_tasks(self.repo, rows, user)}


# ------------------------------------------------------------------------------------------ the tree


def test_units_are_listed_depth_first_with_their_depth_and_the_units_of_one_parent_in_the_order_they_were_added(repo):
    tree = Tree(repo)
    org.add_unit(repo, "ענף ב")
    names = [(unit.name, depth) for unit, depth in org.unit_rows(org.list_units(repo))]
    assert names == [("ענף א", 0), ("מדור 1", 1), ("צוות 1א", 2), ("מדור 2", 1), ("ענף ב", 0)]
    assert org.unit_path(org.list_units(repo), tree.t1) == "ענף א / מדור 1 / צוות 1א"
    assert org.unit_path(org.list_units(repo), 9999) == ""


def test_descendants_are_the_unit_and_everything_below_it_at_any_depth(repo):
    tree = Tree(repo)
    items = org.list_units(repo)
    assert org.descendant_ids(items, tree.branch) == {tree.branch, tree.s1, tree.s2, tree.t1}
    assert org.descendant_ids(items, tree.s1) == {tree.s1, tree.t1}
    assert org.descendant_ids(items, tree.t1) == {tree.t1}


def test_a_unit_needs_a_name_and_an_existing_parent(repo):
    assert "שם היחידה" in errors(org.add_unit, repo, "   ")
    assert errors(org.add_unit, repo, "מדור", 9999) == "היחידה לא נמצאה"
    assert org.list_units(repo) == []


def test_two_units_of_one_parent_cannot_share_a_name_in_any_letter_case_but_other_parents_can(repo):
    tree = Tree(repo)
    assert "כבר יש יחידה" in errors(org.add_unit, repo, "מדור 1", tree.branch)
    assert "כבר יש יחידה" in errors(org.add_unit, repo, " ענף א ")  # top units too: SQLite sees NULL parents as unequal
    org.add_unit(repo, "Alpha")
    assert "כבר יש יחידה" in errors(org.add_unit, repo, "ALPHA")
    org.add_unit(repo, "מדור 1", tree.s2)  # under another parent the same name is fine
    assert "כבר יש יחידה" in errors(org.rename_unit, repo, tree.s2, "מדור 1")  # a rename is checked too


def test_a_unit_is_renamed_and_keeps_its_place_and_may_keep_its_own_name(repo):
    tree = Tree(repo)
    org.rename_unit(repo, tree.s1, "מדור א")
    org.rename_unit(repo, tree.s1, "מדור א")
    assert [unit.name for unit in org.list_units(repo) if unit.id == tree.s1] == ["מדור א"]
    assert errors(org.rename_unit, repo, 9999, "x") == "היחידה לא נמצאה"
    assert "שם היחידה" in errors(org.rename_unit, repo, tree.s1, "")


def test_the_root_folder_is_only_text_nothing_is_looked_up(repo):
    unit = org.add_unit(repo, "ענף", root_folder="  \\\\server\\share\\ענף  ")
    assert org.list_units(repo)[0].root_folder == "\\\\server\\share\\ענף"
    org.set_root_folder(repo, unit, r"Z:\does\not\exist")
    assert org.list_units(repo)[0].root_folder == r"Z:\does\not\exist"
    org.set_root_folder(repo, unit, "")
    assert org.list_units(repo)[0].root_folder == ""


def test_moving_a_unit_takes_what_is_below_it_along_and_puts_it_last_among_its_new_siblings(repo):
    tree = Tree(repo)
    org.move_unit(repo, tree.s1, tree.s2)
    items = org.list_units(repo)
    assert [(u.name, d) for u, d in org.unit_rows(items)] == [("ענף א", 0), ("מדור 2", 1), ("מדור 1", 2), ("צוות 1א", 3)]
    org.move_unit(repo, tree.s1, None)  # a unit may become a top unit
    assert {u.id: u.parent_id for u in org.list_units(repo)}[tree.s1] is None
    assert [u.name for u, _ in org.unit_rows(org.list_units(repo))][-2:] == ["מדור 1", "צוות 1א"]


def test_a_unit_cannot_go_under_itself_or_under_a_unit_below_it(repo):
    tree = Tree(repo)
    assert "אל עצמה" in errors(org.move_unit, repo, tree.s1, tree.s1)
    assert "אל עצמה" in errors(org.move_unit, repo, tree.s1, tree.t1)
    assert "אל עצמה" in errors(org.move_unit, repo, tree.branch, tree.t1)
    assert errors(org.move_unit, repo, tree.s1, 9999) == "היחידה לא נמצאה"
    assert errors(org.move_unit, repo, 9999, None) == "היחידה לא נמצאה"
    assert {u.id: u.parent_id for u in org.list_units(repo)}[tree.s1] == tree.branch  # nothing changed


def test_a_move_that_would_make_two_siblings_share_a_name_is_refused_and_a_move_to_the_same_parent_changes_nothing(repo):
    tree = Tree(repo)
    other = org.add_unit(repo, "מדור 1", tree.t1)  # a unit with the name of s1, under t1
    assert "כבר יש יחידה" in errors(org.move_unit, repo, other, tree.branch)
    before = org.list_units(repo)
    org.move_unit(repo, tree.s1, tree.branch)
    assert org.list_units(repo) == before


def test_a_unit_with_units_or_people_in_it_is_not_removed_and_the_message_counts_them(repo):
    tree = Tree(repo)
    assert errors(org.delete_unit, repo, tree.branch) == "אי אפשר להסיר את היחידה: יש בה 2 יחידות משנה ואדם אחד. יש להעביר או להסיר אותם קודם"
    assert "יחידת משנה אחת ו־2 אנשים" in errors(org.delete_unit, repo, tree.s1)  # t1 and two people
    assert errors(org.delete_unit, repo, tree.s2).startswith("אי אפשר להסיר את היחידה: יש בה 2 אנשים.")
    parent = org.add_unit(repo, "אב")
    lonely = org.add_unit(repo, "ריקה", parent)
    assert errors(org.delete_unit, repo, parent).startswith("אי אפשר להסיר את היחידה: יש בה יחידת משנה אחת.")
    org.delete_unit(repo, lonely)
    assert lonely not in {u.id for u in org.list_units(repo)}
    assert errors(org.delete_unit, repo, lonely) == "היחידה לא נמצאה"


def test_a_unit_is_removed_once_it_is_empty_and_its_people_stay(repo):
    tree = Tree(repo)
    org.remove_user(repo, tree.t1_head)
    org.remove_user(repo, tree.t1_member)
    org.delete_unit(repo, tree.t1)
    assert tree.t1 not in {u.id for u in org.list_units(repo)}
    assert org.get_person(repo, tree.t1_head).unit_id is None  # the person is still there, in no unit


def test_a_person_in_a_unit_without_a_role_keeps_the_unit_from_being_removed_and_is_not_archived(repo):
    unit = org.add_unit(repo, "ענף")
    placed = person(repo, "מישהו", unit)  # a unit and no role
    assert "אדם אחד" in errors(org.delete_unit, repo, unit)
    assert "משויך ליחידה" in errors(repo.set_person_archived, placed, True)  # nobody sees an archived person there
    assert not repo.conn.execute("SELECT archived FROM person WHERE id = ?", (placed,)).fetchone()[0]


def test_an_archived_person_is_not_put_in_a_unit_and_cannot_become_the_first_head(repo):
    unit = org.add_unit(repo, "ענף")
    gone = repo.add_person("דנה")
    repo.set_person_archived(gone, True)
    assert "בארכיון" in errors(org.assign, repo, gone, unit, "member")
    assert "בארכיון" in errors(org.first_setup, repo, "דנה", "ענף ב", "1234")
    assert not org.login_required(repo)  # the failed set-up left nothing behind
    org.assign(repo, gone, None, None)  # taking an archived person out of the organisation is still fine
    repo.set_person_archived(gone, False)
    org.assign(repo, gone, unit, "member")


def test_a_unit_path_survives_a_loop_made_by_hand(repo):
    a, b = org.add_unit(repo, "א"), org.add_unit(repo, "ב")
    repo.conn.execute("UPDATE org_unit SET parent_id = ? WHERE id = ?", (b, a))
    repo.conn.execute("UPDATE org_unit SET parent_id = ? WHERE id = ?", (a, b))
    repo.conn.commit()
    assert org.unit_path(org.list_units(repo), a)  # it ends


# ------------------------------------------------------------------------------------------ people and roles


def test_every_role_has_a_hebrew_label_and_the_four_roles_are_the_ones_of_the_database(repo):
    assert list(org.ROLES) == ["branch_head", "section_head", "team_head", "member"]
    assert list(org.ROLES.values()) == ["ראש ענף", "ראש מדור", "ראש צוות", "חבר צוות"]
    tree = Tree(repo)
    assert org.get_person(repo, tree.s1_head).role_label == "ראש מדור"
    assert org.get_person(repo, tree.outsider).role_label == ""


def test_a_person_is_placed_with_a_unit_and_a_role_and_the_role_needs_a_unit(repo):
    tree = Tree(repo)
    found = org.get_person(repo, tree.s1_head)
    assert (found.name, found.unit_id, found.unit_name, found.role, found.has_code) == ("יואב לוי", tree.s1, "מדור 1", "section_head", False)
    assert errors(org.assign, repo, tree.outsider, None, "member") == "תפקיד דורש יחידה"
    assert errors(org.assign, repo, tree.outsider, tree.s1, "boss") == "התפקיד אינו תקין"
    assert errors(org.assign, repo, tree.outsider, 9999, "member") == "היחידה לא נמצאה"
    assert errors(org.assign, repo, 9999, tree.s1, "member") == "האדם לא נמצא"
    assert org.get_person(repo, tree.outsider).unit_id is None


def test_the_people_are_listed_alphabetically_without_the_archived_ones_and_with_their_place(repo):
    tree = Tree(repo)
    org.remove_user(repo, tree.s2_member)  # (a user is not archived: see the next test)
    repo.set_person_archived(tree.s2_member, True)
    names = [p.name for p in org.list_people(repo)]
    assert names == sorted(names) and "טל אבני" not in names and len(names) == 7
    assert org.get_person(repo, tree.s2_member) is not None  # an archived person can still be read by id


def test_a_user_is_not_archived_before_he_is_removed_from_the_organisation(repo):
    tree = Tree(repo)
    assert "מבנה ארגוני" in errors(repo.set_person_archived, tree.s2_member, True)
    assert org.get_person(repo, tree.s2_member) in org.list_people(repo)
    repo.set_person_archived(tree.s2_member, False)  # un-archiving is always fine
    org.assign(repo, tree.s2_member, tree.s2, None)  # in a unit, but no longer a user
    assert "משויך ליחידה" in errors(repo.set_person_archived, tree.s2_member, True)
    org.remove_user(repo, tree.s2_member)  # out of the organisation: now he may be archived
    repo.set_person_archived(tree.s2_member, True)
    assert org.get_person(repo, tree.s2_member) not in org.list_people(repo)


def test_a_person_without_a_role_loses_his_code_and_removing_a_user_keeps_the_person_and_his_tasks(repo):
    tree = Tree(repo)
    org.set_code(repo, tree.head, "ראשון1")
    org.set_code(repo, tree.s1_head, "שני2שני")
    task = tree.task("משימה", responsible_id=tree.s1_head)
    org.assign(repo, tree.s1_head, tree.s1, None)  # still in the unit, no longer a user
    placed = org.get_person(repo, tree.s1_head)
    assert (placed.unit_id, placed.role, placed.has_code) == (tree.s1, None, False)
    org.remove_user(repo, tree.s1_head)
    gone = org.get_person(repo, tree.s1_head)
    assert (gone.unit_id, gone.role, gone.has_code) == (None, None, False)
    assert repo.get_task(task)["responsible_id"] == tree.s1_head  # the person and his task are untouched
    assert org.find_user_by_code(repo, "שני2שני") is None


# ------------------------------------------------------------------------------------------ codes


def test_a_code_needs_a_user_and_at_least_four_characters_and_spaces_around_it_do_not_count(repo):
    tree = Tree(repo)
    assert errors(org.set_code, repo, tree.head, "abc") == "הקוד חייב להכיל לפחות 4 תווים"
    assert errors(org.set_code, repo, tree.head, "  ab  ") == "הקוד חייב להכיל לפחות 4 תווים"
    assert "לפני הגדרת קוד" in errors(org.set_code, repo, tree.outsider, "abcd")  # no role: not a user
    assert "לפני הגדרת קוד" in errors(org.set_code, repo, 9999, "abcd")
    assert not org.login_required(repo)
    org.set_code(repo, tree.head, "  abcd  ")
    assert org.find_user_by_code(repo, "abcd").id == tree.head


def test_two_users_cannot_have_the_same_code_and_the_message_does_not_say_whose(repo):
    tree = Tree(repo)
    org.set_code(repo, tree.head, "shared-code")
    message = errors(org.set_code, repo, tree.s1_head, "shared-code")
    assert message == "הקוד הזה כבר בשימוש. יש לבחור קוד אחר"
    for name in ("דנה", "כהן", "ענף"):
        assert name not in message
    assert not org.get_person(repo, tree.s1_head).has_code
    org.set_code(repo, tree.head, "shared-code")  # the same user may set his own code again
    org.set_code(repo, tree.head, "another-code")
    org.set_code(repo, tree.s1_head, "shared-code")  # and the old one is free again


def test_the_code_itself_is_never_written_anywhere_only_a_hash(ws):
    repo = ws.repo
    tree = Tree(repo)
    code = "zxqjvw7-vault"
    key = org.set_code(repo, tree.head, code)
    stored = repo.conn.execute("SELECT code_hash FROM person WHERE id = ?", (tree.head,)).fetchone()[0]
    rounds, salt, digest = stored.split("$")
    assert int(rounds) == org.CODE_ROUNDS and logic.check_password(code, stored)
    # no column of any table holds it, and neither does the file itself
    for (table,) in repo.conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall():
        for row in repo.conn.execute(f"SELECT * FROM {table}"):
            assert not any(code in str(value) or key in str(value) for value in row), table
    repo.conn.commit()
    data = ws.db_path.read_bytes()
    assert code.encode() not in data and key.encode() not in data
    other = sqlite3.connect(ws.db_path)  # a second look at the file with a plain connection
    try:
        assert code not in "".join(str(v) for row in other.execute("SELECT * FROM person") for v in row)
    finally:
        other.close()


def test_the_same_code_is_hashed_with_a_different_salt_for_each_user(repo):
    tree = Tree(repo)
    org.set_code(repo, tree.head, "abcd")
    org.assign(repo, tree.head, tree.branch, "branch_head")
    first = repo.conn.execute("SELECT code_hash FROM person WHERE id = ?", (tree.head,)).fetchone()[0]
    org.set_code(repo, tree.head, "abcd")
    second = repo.conn.execute("SELECT code_hash FROM person WHERE id = ?", (tree.head,)).fetchone()[0]
    assert first != second and logic.check_password("abcd", second)


def test_the_code_identifies_the_user_and_a_wrong_code_finds_nobody(repo):
    tree = Tree(repo)
    org.set_code(repo, tree.head, "ראשון-1")
    org.set_code(repo, tree.s1_head, "שני-22")
    org.set_code(repo, tree.t1_member, "שלישי333")
    assert org.find_user_by_code(repo, "שני-22").id == tree.s1_head
    assert org.find_user_by_code(repo, " שלישי333 ").name == "רן שחר"
    assert org.find_user_by_code(repo, "ראשון-1").role == "branch_head"
    for wrong in ("", "   ", "ראשון", "ראשון-2", "שני-2", "x" * 500):
        assert org.find_user_by_code(repo, wrong) is None


def test_a_workspace_asks_for_a_code_only_when_somebody_has_one(repo):
    tree = Tree(repo)
    assert not org.login_required(repo)
    org.set_code(repo, tree.head, "abcd")
    assert org.login_required(repo)
    org.remove_user(repo, tree.head)
    assert not org.login_required(repo)


def test_the_first_code_must_be_a_branch_heads_and_a_refused_code_changes_nothing(repo):
    tree = Tree(repo)
    assert "הקוד הראשון חייב להיות של ראש ענף" in errors(org.set_code, repo, tree.s1_head, "abcd")
    assert not org.login_required(repo) and repo.get_setting(org.RECOVERY_SETTING) is None
    org.set_code(repo, tree.head, "efgh")
    org.set_code(repo, tree.s1_head, "abcd")  # afterwards anybody may get one


def test_the_last_branch_head_with_a_code_stays_while_others_have_codes(repo):
    tree = Tree(repo)
    org.set_code(repo, tree.head, "abcd")
    org.set_code(repo, tree.s1_head, "efgh")
    message = errors(org.remove_user, repo, tree.head)
    assert "חייב להישאר ראש ענף" in message
    assert "חייב להישאר ראש ענף" in errors(org.assign, repo, tree.head, tree.branch, "member")  # nor demoted
    assert org.get_person(repo, tree.head).role == "branch_head" and org.get_person(repo, tree.head).has_code
    second = person(repo, "ראש ענף נוסף", tree.branch, "branch_head")
    org.set_code(repo, second, "ijkl")
    org.remove_user(repo, tree.head)  # now another head remains
    assert org.can_edit(repo, org.get_person(repo, second))


def test_removing_the_only_user_with_a_code_turns_the_login_and_the_recovery_key_off(repo):
    tree = Tree(repo)
    key = org.set_code(repo, tree.head, "abcd")
    assert org.recovery_key_ok(repo, key)
    org.remove_user(repo, tree.head)
    assert not org.login_required(repo) and repo.get_setting(org.RECOVERY_SETTING) is None
    assert not org.recovery_key_ok(repo, key)


def test_who_may_edit_the_organisation(repo):
    tree = Tree(repo)
    assert org.can_edit(repo, None) and org.can_edit(repo, org.get_person(repo, tree.s1_head))  # the first set-up
    org.set_code(repo, tree.head, "abcd")
    org.set_code(repo, tree.s1_head, "efgh")
    assert org.can_edit(repo, org.get_person(repo, tree.head))
    assert not org.can_edit(repo, org.get_person(repo, tree.s1_head))
    assert not org.can_edit(repo, None)


# ------------------------------------------------------------------------------------------ the recovery key

KEY_FORMAT = re.compile(rf"^[{org.KEY_ALPHABET}]{{4}}(-[{org.KEY_ALPHABET}]{{4}}){{3}}$")


def test_the_key_alphabet_has_no_characters_that_look_like_each_other():
    assert len(org.KEY_ALPHABET) == len(set(org.KEY_ALPHABET)) == 32
    assert not set("IO01l") & set(org.KEY_ALPHABET)
    assert org.KEY_GROUPS * org.KEY_GROUP_LENGTH == 16


def test_the_first_code_makes_a_recovery_key_of_sixteen_characters_in_groups_and_stores_only_its_hash(repo):
    tree = Tree(repo)
    key = org.set_code(repo, tree.head, "abcd")
    assert KEY_FORMAT.match(key) and len(key.replace("-", "")) == 16
    stored = repo.get_setting(org.RECOVERY_SETTING)
    assert key not in stored and key.replace("-", "") not in stored and logic.check_password(key.replace("-", ""), stored)
    assert org.set_code(repo, tree.s1_head, "efgh") is None  # only the first code makes a key
    assert org.set_code(repo, tree.head, "ijkl") is None  # and changing a code does not
    assert org.recovery_key_ok(repo, key)


def test_keys_differ_each_time_and_the_check_ignores_case_dashes_and_spaces(repo):
    tree = Tree(repo)
    key = org.set_code(repo, tree.head, "abcd")
    assert org.recovery_key_ok(repo, key.lower()) and org.recovery_key_ok(repo, key.replace("-", " "))
    assert org.recovery_key_ok(repo, f"  {key}  ".replace("-", ""))
    assert not org.recovery_key_ok(repo, key[:-1] + ("A" if key[-1] != "A" else "B"))
    assert not org.recovery_key_ok(repo, "") and not org.recovery_key_ok(repo, "abcd")
    org.remove_user(repo, tree.head)
    org.assign(repo, tree.head, tree.branch, "branch_head")
    again = org.set_code(repo, tree.head, "abcd")  # the first code once more: a new key
    assert again != key and not org.recovery_key_ok(repo, key) and org.recovery_key_ok(repo, again)


def test_there_is_no_recovery_key_before_the_first_code(repo):
    assert not org.recovery_key_ok(repo, "ABCD-EFGH-JKLM-NPQR") and not org.recovery_key_ok(repo, "")


def test_with_the_key_a_new_code_is_set_for_a_branch_head_and_only_for_one(repo):
    tree = Tree(repo)
    key = org.set_code(repo, tree.head, "forgotten1")
    org.set_code(repo, tree.s1_head, "efgh")
    assert [p.name for p in org.branch_heads(repo)] == ["דנה כהן"]
    assert errors(org.recover_code, repo, "AAAA-AAAA-AAAA-AAAA", tree.head, "newcode") == "מפתח השחזור שגוי"
    assert errors(org.recover_code, repo, key, tree.s1_head, "newcode") == "אפשר להגדיר קוד חדש רק לראש ענף"
    assert "הקוד חייב" in errors(org.recover_code, repo, key, tree.head, "ab")
    assert "כבר בשימוש" in errors(org.recover_code, repo, key, tree.head, "efgh")
    assert org.find_user_by_code(repo, "forgotten1").id == tree.head  # still the old one: every refusal changed nothing
    org.recover_code(repo, key.lower(), tree.head, "newcode")
    assert org.find_user_by_code(repo, "forgotten1") is None and org.find_user_by_code(repo, "newcode").id == tree.head


# ------------------------------------------------------------------------------------------ the lockout


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_five_wrong_codes_in_a_row_make_the_login_wait_thirty_seconds_and_then_twice_as_long():
    clock = FakeClock()
    lockout = org.Lockout(clock)
    for _ in range(4):
        lockout.failed()
        assert lockout.wait_left() == 0  # four wrong codes cost nothing
    lockout.failed()
    assert lockout.wait_left() == 30
    clock.now += 10
    assert lockout.wait_left() == 20
    clock.now += 19.5
    assert lockout.wait_left() == 1
    clock.now += 1
    assert lockout.wait_left() == 0  # the wait is over: one more try
    lockout.failed()  # wrong again
    assert lockout.wait_left() == 60
    clock.now += 60
    lockout.failed()
    assert lockout.wait_left() == 120
    clock.now += 120
    for expected in (240, 480, 960, 1920, 3600, 3600):  # doubling, but never beyond an hour
        lockout.failed()
        assert lockout.wait_left() == expected
        clock.now += expected


def test_a_right_code_forgives_the_wrong_ones_before_it():
    clock = FakeClock()
    lockout = org.Lockout(clock)
    for _ in range(4):
        lockout.failed()
    lockout.succeeded()
    for _ in range(4):
        lockout.failed()
    assert lockout.wait_left() == 0  # the counter started again: these are four, not eight
    lockout.failed()
    assert lockout.wait_left() == 30
    lockout.succeeded()
    assert lockout.wait_left() == 0


def test_the_program_has_one_lockout_for_all_workspaces_and_a_new_one_starts_free():
    assert isinstance(org.LOGIN_LOCKOUT, org.Lockout) and org.LOGIN_LOCKOUT.wait_left() == 0
    assert org.Lockout().wait_left() == 0  # nothing is stored: a new start of the program forgets the wrong codes


# ------------------------------------------------------------------------------------------ who sees what


def test_a_task_belongs_to_the_unit_of_the_responsible_person_or_else_of_the_one_who_entered_it(repo):
    tree = Tree(repo)
    task = tree.task("x", responsible_id=tree.t1_member, enterer_id=tree.s2_member)
    row = next(r for r in repo.all_tasks(TODAY) if r.id == task)
    unit_of = dict(repo.conn.execute("SELECT id, unit_id FROM person WHERE unit_id IS NOT NULL"))
    assert org.task_unit(row, unit_of) == tree.t1  # the responsible person wins
    row.responsible_id = tree.outsider  # no unit: the enterer's unit
    assert org.task_unit(row, unit_of) == tree.s2
    row.responsible_id = None  # nobody responsible: the enterer's unit as well
    assert org.task_unit(row, unit_of) == tree.s2
    row.enterer_id = None
    assert org.task_unit(row, unit_of) is None
    row.enterer_id, row.responsible_id = tree.outsider, tree.outsider
    assert org.task_unit(row, unit_of) is None


def test_the_units_a_user_sees_by_his_place(repo):
    tree = Tree(repo)
    items = org.list_units(repo)
    place = lambda who: org.visible_unit_ids(items, org.get_person(repo, who))  # noqa: E731
    assert place(tree.head) == {tree.branch, tree.s1, tree.s2, tree.t1}
    assert place(tree.s1_head) == {tree.s1, tree.t1}
    assert place(tree.t1_head) == {tree.t1}
    assert place(tree.s1_member) == {tree.s1}  # a member: his own unit only, not the ones below
    assert place(tree.outsider) == set()


def test_every_role_sees_what_its_place_gives_it(repo):
    tree = Tree(repo)
    tree.task("של צוות 1א", responsible_id=tree.t1_member)
    tree.task("של מדור 1", responsible_id=tree.s1_member)
    tree.task("של מדור 2", responsible_id=tree.s2_member)
    tree.task("של הראש", responsible_id=tree.head)
    tree.task("בלי יחידה", responsible_id=tree.outsider)
    tree.task("בלי אחראי ובלי מזין")
    assert tree.seen_by(tree.head) == {"של צוות 1א", "של מדור 1", "של מדור 2", "של הראש", "בלי יחידה", "בלי אחראי ובלי מזין"}
    assert tree.seen_by(tree.s1_head) == {"של צוות 1א", "של מדור 1"}
    assert tree.seen_by(tree.s2_head) == {"של מדור 2"}
    assert tree.seen_by(tree.t1_head) == {"של צוות 1א"}
    assert tree.seen_by(tree.t1_member) == {"של צוות 1א"}
    assert tree.seen_by(tree.s1_member) == {"של מדור 1"}  # the tasks of his unit, not those of the team below it
    assert tree.seen_by(tree.s2_member) == {"של מדור 2"}
    assert tree.seen_by(tree.outsider) == {"בלי יחידה"}  # a person in no unit sees what concerns him


def test_a_task_without_a_responsible_person_belongs_to_the_unit_of_whoever_entered_it(repo):
    tree = Tree(repo)
    tree.task("הוזנה בצוות", enterer_id=tree.t1_member)
    tree.task("אחראי בלי יחידה, הוזנה במדור 2", responsible_id=tree.outsider, enterer_id=tree.s2_member)
    assert tree.seen_by(tree.t1_head) == {"הוזנה בצוות"}
    assert tree.seen_by(tree.s2_head) == {"אחראי בלי יחידה, הוזנה במדור 2"}
    assert tree.seen_by(tree.s1_head) == {"הוזנה בצוות"}


def test_a_task_of_nobodys_unit_is_seen_by_the_branch_heads_and_by_nobody_else(repo):
    tree = Tree(repo)
    tree.task("יתומה", responsible_id=tree.outsider)
    second = person(repo, "ראש ענף ב", org.add_unit(repo, "ענף ב"), "branch_head")
    assert "יתומה" in tree.seen_by(tree.head) and "יתומה" in tree.seen_by(second)
    for who in (tree.s1_head, tree.s2_head, tree.t1_head, tree.s1_member, tree.t1_member):
        assert tree.seen_by(who) == set()


def test_a_branch_head_sees_his_branch_and_not_another_one(repo):
    tree = Tree(repo)
    other_unit = org.add_unit(repo, "ענף ב")
    other_head = person(repo, "ראש ענף ב", other_unit, "branch_head")
    other_member = person(repo, "חבר ענף ב", other_unit, "member")
    tree.task("בענף א", responsible_id=tree.t1_member)
    tree.task("בענף ב", responsible_id=other_member)
    assert tree.seen_by(tree.head) == {"בענף א"} and tree.seen_by(other_head) == {"בענף ב"}


def test_a_user_always_sees_the_tasks_where_he_is_responsible_participant_issuer_or_enterer(repo):
    tree = Tree(repo)
    far = tree.t1_member  # the tasks belong to a unit that a member of מדור 2 does not see
    user = tree.s2_member
    tree.task("אחראי", responsible_id=user, enterer_id=far)
    tree.task("משתתף", responsible_id=far, participants=[user])
    tree.task("נותן", responsible_id=far, issuer_id=user)
    tree.task("מזין", responsible_id=far, enterer_id=user)
    tree.task("לא קשור", responsible_id=far)
    assert tree.seen_by(user) == {"אחראי", "משתתף", "נותן", "מזין"}
    assert tree.seen_by(tree.s1_head) == {"משתתף", "נותן", "מזין", "לא קשור"}  # the unit of "far", as ever


def test_a_task_of_a_user_with_no_unit_of_his_own_still_shows_to_him_as_participant(repo):
    tree = Tree(repo)
    tree.task("משתתף", responsible_id=tree.t1_member, participants=[tree.outsider])
    assert tree.seen_by(tree.outsider) == {"משתתף"}


def test_archived_tasks_follow_the_same_rules(repo):
    tree = Tree(repo)
    task = tree.task("בארכיון", responsible_id=tree.t1_member)
    repo.set_task_archived(task, True)
    rows = repo.all_tasks(TODAY)
    assert [r.title for r in org.visible_tasks(repo, rows, org.get_person(repo, tree.t1_head))] == ["בארכיון"]
    assert org.visible_tasks(repo, rows, org.get_person(repo, tree.s2_head)) == []


def test_a_user_who_is_gone_sees_nothing(repo):
    tree = Tree(repo)
    tree.task("משימה", responsible_id=tree.head)
    assert org.visible_tasks(repo, repo.all_tasks(TODAY), None) == []


def test_only_the_branch_head_of_the_only_top_unit_sees_everything(repo):
    tree = Tree(repo)
    head = org.get_person(repo, tree.head)
    assert org.sees_everything(repo, None)
    assert org.sees_everything(repo, head)
    assert not org.sees_everything(repo, org.get_person(repo, tree.s1_head))
    assert not org.sees_everything(repo, org.get_person(repo, tree.s1_member))
    org.add_unit(repo, "ענף ב")  # a second branch: nobody sees all of it
    assert not org.sees_everything(repo, head)


def test_a_branch_head_of_a_unit_that_is_not_a_top_unit_does_not_see_everything(repo):
    tree = Tree(repo)
    deep = person(repo, "ראש עמוק", tree.s1, "branch_head")
    assert not org.sees_everything(repo, org.get_person(repo, deep))
