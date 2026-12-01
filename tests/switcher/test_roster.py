import json

import pytest

from switcher.roster import Entry, Roster
from switcher.setup import seed_roster


def test_roundtrip_keeps_every_field(tmp_path):
    r = Roster([Entry("a", "~/git/a"), Entry("b", "~/git/b", permissions="normal", resume_by_name=True)])
    r.save(tmp_path / "roster.json")
    assert Roster.load(tmp_path / "roster.json").entries == r.entries


def test_saved_file_only_spells_out_non_default_fields(tmp_path):
    Roster([Entry("a", "~/git/a")]).save(tmp_path / "roster.json")
    assert json.loads((tmp_path / "roster.json").read_text()) == {"agents": [{"name": "a", "dir": "~/git/a"}]}


def test_add_rejects_a_duplicate_name_and_remove_returns_the_entry():
    r = Roster([Entry("a", "~/a")])
    with pytest.raises(ValueError):
        r.add(Entry("a", "~/other"))
    r.add(Entry("b", "~/b"))
    assert r.remove("a") == Entry("a", "~/a")
    assert [e.name for e in r.entries] == ["b"]
    with pytest.raises(KeyError):
        r.remove("a")


@pytest.mark.parametrize("bad", ["my agent", "a;b", "$(x)", "`x`", "", "a/b", "-x", "a\nb"])
def test_a_name_that_is_not_safe_to_type_into_a_shell_is_refused(bad, tmp_path):
    # The name is typed into a shell and is also the bridge identity, so spaces and shell characters are never valid.
    with pytest.raises(ValueError, match="name"):
        Entry(bad, "~/x")
    (tmp_path / "r.json").write_text(json.dumps({"agents": [{"name": bad, "dir": "~/x"}]}))
    with pytest.raises(ValueError):
        Roster.load(tmp_path / "r.json")


def test_ordinary_names_are_accepted():
    assert [Entry(n, "~/x").name for n in ("web-platform", "worker-ad3", "a.b_c", "x")] == ["web-platform", "worker-ad3", "a.b_c", "x"]


def test_save_leaves_another_process_temp_file_alone(tmp_path):
    other = tmp_path / "roster.json.tmp"
    other.write_text("someone else is mid-write")
    Roster([Entry("a", "~/a")]).save(tmp_path / "roster.json")
    assert other.read_text() == "someone else is mid-write"
    assert Roster.load(tmp_path / "roster.json").entries == [Entry("a", "~/a")]


def test_a_missing_file_is_an_empty_roster_but_a_corrupt_one_is_an_error(tmp_path):
    assert Roster.load(tmp_path / "nope.json").entries == []
    bad = tmp_path / "bad.json"
    bad.write_text('{"agents": [')
    with pytest.raises(ValueError):
        Roster.load(bad)


def test_the_seed_is_only_installed_when_asked_for(tmp_path):
    """The full install behaviour lives in tests/test_install.py; this pins the roster side of it."""
    target = tmp_path / "home" / ".config" / "blur-agents" / "roster.json"
    seed = tmp_path / "seed.json"
    seed.write_text('{"agents": [{"name": "a", "dir": "~/git/a"}]}\n')
    seed_roster(target, None)
    assert json.loads(target.read_text()) == {"agents": []}
    target.unlink()
    seed_roster(target, seed)
    assert target.read_text() == seed.read_text()
    target.write_text('{"agents": []}')
    seed_roster(target, seed)
    assert target.read_text() == '{"agents": []}'


def test_a_conversation_id_roundtrips_and_is_only_written_when_set(tmp_path):
    r = Roster([Entry("a", "~/git/a", session_id="2acdbb83-cad6-4412-9456-e2a0a7403cc9"), Entry("b", "~/git/b")])
    r.save(tmp_path / "roster.json")
    assert Roster.load(tmp_path / "roster.json").entries == r.entries
    saved = json.loads((tmp_path / "roster.json").read_text())["agents"]
    assert saved[0]["session_id"] == "2acdbb83-cad6-4412-9456-e2a0a7403cc9" and "session_id" not in saved[1]


def test_a_conversation_id_that_is_not_safe_to_type_into_a_shell_is_refused():
    with pytest.raises(ValueError, match="session_id"):
        Entry("a", "~/a", session_id="abc; rm -rf ~")


def test_a_group_roundtrips_and_is_only_written_when_set(tmp_path):
    r = Roster([Entry("a", "~/git/a", group="DEV"), Entry("b", "~/git/b")])
    r.save(tmp_path / "roster.json")
    assert Roster.load(tmp_path / "roster.json").entries == r.entries
    assert json.loads((tmp_path / "roster.json").read_text()) == {"agents": [
        {"name": "a", "dir": "~/git/a", "group": "DEV"},
        {"name": "b", "dir": "~/git/b"},
    ]}


def test_a_group_that_is_not_a_string_is_an_error(tmp_path):
    path = tmp_path / "roster.json"
    path.write_text(json.dumps({"agents": [{"name": "a", "dir": "/a", "group": 3}]}))
    with pytest.raises(ValueError):
        Roster.load(path)


def test_set_group_changes_one_entry_and_rejects_an_unknown_name():
    r = Roster([Entry("a", "~/a"), Entry("b", "~/b")])
    r.set_group("b", "OPS")
    assert [e.group for e in r.entries] == [None, "OPS"]
    r.set_group("b", None)
    assert [e.group for e in r.entries] == [None, None]
    with pytest.raises(KeyError):
        r.set_group("nope", "OPS")
