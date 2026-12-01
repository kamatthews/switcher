import json

from switcher.prefs import Prefs


def test_a_missing_file_gives_the_defaults(tmp_path):
    p = Prefs.load(tmp_path / "prefs.json")
    assert p.collapsed == set() and p.notify is True and p.last_group is None


def test_a_corrupt_file_gives_the_defaults(tmp_path):
    f = tmp_path / "prefs.json"
    f.write_text("{not json")
    assert Prefs.load(f) == Prefs(collapsed=set())


def test_a_file_of_the_wrong_shape_gives_the_defaults(tmp_path):
    f = tmp_path / "prefs.json"
    f.write_text(json.dumps({"collapsed": "oops", "notify": "yes", "last_group": 3}))
    assert Prefs.load(f) == Prefs(collapsed=set())


def test_save_then_load_roundtrips(tmp_path):
    f = tmp_path / "sub" / "prefs.json"
    Prefs(collapsed={"dev", "ops"}, notify=False, last_group="dev").save(f)
    got = Prefs.load(f)
    assert got.collapsed == {"dev", "ops"} and got.notify is False and got.last_group == "dev"


def test_save_leaves_no_temp_file_behind(tmp_path):
    f = tmp_path / "prefs.json"
    Prefs(collapsed=set()).save(f)
    assert [p.name for p in tmp_path.iterdir()] == ["prefs.json"]
