"""Per-user settings: atomic writes, corruption recovery, inert recents, history clearing."""

from __future__ import annotations

import os

import pytest
import yaml

from researchmanager import settings as st
from researchmanager.errors import RMError


def test_defaults_when_missing(tmp_appdata):
    s = st.load()
    assert s.recents == [] and s.theme == "light" and not s.recovered_from_corruption


def test_hebrew_round_trip(tmp_appdata):
    s = st.Settings()
    st.add_recent(s, name="מחלקת מחקר — ניסויים", path=r"C:\עבודה\סביבה אחת.rmdb", workspace_uid="abc")
    st.remember_dir(s, "backup", r"D:\גיבויים")
    s.actor_label = "ישראל ישראלי"
    s.theme = "dark"
    st.save(s)
    loaded = st.load()
    assert loaded.recents[0].name == "מחלקת מחקר — ניסויים"
    assert loaded.recents[0].path == r"C:\עבודה\סביבה אחת.rmdb"
    assert loaded.last_dirs["backup"] == r"D:\גיבויים"
    assert loaded.actor_label == "ישראל ישראלי" and loaded.theme == "dark"
    assert "מחלקת" in st.app_paths.settings_file().read_text(encoding="utf-8")  # not \u-escaped


def test_recents_dedupe_order_and_cap(tmp_appdata):
    s = st.Settings()
    for i in range(30):
        st.add_recent(s, name=f"w{i}", path=rf"C:\w\{i}.rmdb")
    assert len(s.recents) == st.MAX_RECENTS and s.recents[0].name == "w29"
    st.add_recent(s, name="again", path=r"c:/w/25.rmdb")  # same path, different spelling
    assert s.recents[0].name == "again"
    assert sum(1 for r in s.recents if r.path.lower().endswith("25.rmdb")) == 1


def test_clear_history_and_remove_touch_only_settings(tmp_appdata):
    s = st.Settings()
    st.add_recent(s, name="a", path=r"\\192.0.2.1\share\a.rmdb")
    st.add_recent(s, name="b", path=r"Q:\gone\b.rmdb")
    st.remember_dir(s, "workspace", r"Q:\gone")
    st.remove_recent(s, r"Q:\gone\b.rmdb")
    assert [r.name for r in s.recents] == ["a"]
    st.clear_history(s)
    assert s.recents == [] and s.last_dirs == {} and s.window == {}


def test_corrupt_file_is_moved_aside_and_defaults_used(tmp_appdata):
    f = st.app_paths.settings_file()
    f.parent.mkdir(parents=True)
    f.write_text("recents: [unclosed\n  - : :", encoding="utf-8")
    s = st.load()
    assert s.recovered_from_corruption and s.recents == []
    assert not f.exists()
    assert any(n.startswith("settings.yaml.corrupt-") for n in os.listdir(f.parent))


def test_non_mapping_yaml_is_treated_as_corrupt(tmp_appdata):
    f = st.app_paths.settings_file()
    f.parent.mkdir(parents=True)
    f.write_text("- just\n- a list\n", encoding="utf-8")
    assert st.load().recovered_from_corruption


def test_python_object_tags_are_rejected_not_executed(tmp_appdata):
    f = st.app_paths.settings_file()
    f.parent.mkdir(parents=True)
    f.write_text("theme: !!python/object/apply:os.system ['echo hacked > pwned.txt']\n", encoding="utf-8")
    s = st.load()
    assert s.recovered_from_corruption
    assert not (f.parent / "pwned.txt").exists() and not os.path.exists("pwned.txt")


def test_garbage_entries_are_ignored(tmp_appdata):
    f = st.app_paths.settings_file()
    f.parent.mkdir(parents=True)
    f.write_text(
        yaml.safe_dump(
            {
                "theme": "neon",
                "recents": [{"path": ""}, "junk", {"name": "ok", "path": r"C:\a.rmdb"}, {"path": 5}],
                "last_dirs": {"workspace": r"C:\w", "evil": "x", "backup": 7},
            }
        ),
        encoding="utf-8",
    )
    s = st.load()
    assert s.theme == "light" and [r.path for r in s.recents] == [r"C:\a.rmdb"] and s.last_dirs == {"workspace": r"C:\w"}


def test_atomic_save_keeps_old_file_when_replace_fails(tmp_appdata, monkeypatch):
    s = st.Settings()
    st.add_recent(s, name="old", path=r"C:\old.rmdb")
    st.save(s)
    before = st.app_paths.settings_file().read_bytes()

    def boom(*a, **k):
        raise OSError("disk exploded")

    monkeypatch.setattr(st.os, "replace", boom)
    st.add_recent(s, name="new", path=r"C:\new.rmdb")
    with pytest.raises(RMError) as err:
        st.save(s)
    assert err.value.code == "settings_write"
    assert st.app_paths.settings_file().read_bytes() == before
    assert [n for n in os.listdir(st.app_paths.settings_file().parent) if n.endswith(".tmp")] == []


def test_effective_actor_defaults_to_os_user(tmp_appdata):
    assert st.Settings().effective_actor()
    assert st.Settings(actor_label="  דנה  ").effective_actor() == "דנה"


def test_settings_module_is_free_of_filesystem_probes_of_remembered_paths():
    """Static guard: only our own settings file is read; no probing API appears in this module."""
    import ast
    import inspect

    tree = ast.parse(inspect.getsource(st))
    banned = {"exists", "isdir", "isfile", "stat", "lstat", "realpath", "resolve", "iterdir", "scandir", "listdir", "getsize", "samefile"}
    used = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
    assert not (banned & used), banned & used
