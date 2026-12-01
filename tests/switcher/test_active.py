from switcher.active import IDLE_TIMEOUT_S, ActiveBucket


def test_idle_timeout_is_one_hour():
    assert IDLE_TIMEOUT_S == 3600


def test_new_promotion_goes_to_the_bottom_and_an_existing_one_does_not_move(tmp_path):
    b = ActiveBucket(tmp_path / "active.json")
    b.promote("a")
    b.promote("b")
    b.promote("a")
    assert b.names == ["a", "b"]
    assert b.note_activity("c", 10.0) is True
    assert b.note_activity("a", 11.0) is False  # already in: nothing changes
    assert b.names == ["a", "b", "c"]


def test_expire_removes_a_name_only_after_more_than_3600_seconds(tmp_path):
    b = ActiveBucket(tmp_path / "active.json")
    b.promote("a")
    assert b.expire({"a": 1000.0}, now=4600.0) == []  # exactly 3600 stays
    assert b.expire({"a": 1000.0}, now=4601.0) == ["a"]
    assert b.names == []


def test_expire_treats_a_name_with_no_known_activity_as_idle(tmp_path):
    b = ActiveBucket(tmp_path / "active.json")
    b.promote("ghost")
    assert b.expire({}, now=10_000.0) == ["ghost"]


def test_manual_demote_is_not_undone_by_activity_from_before_it(tmp_path):
    b = ActiveBucket(tmp_path / "active.json")
    b.promote("a")
    b.demote("a", now=500.0)
    assert b.names == []
    assert b.note_activity("a", 400.0) is False  # older than the demotion
    assert b.note_activity("a", 600.0) is True
    assert b.names == ["a"]


def test_move_shifts_a_name_and_clamps_at_the_ends(tmp_path):
    b = ActiveBucket(tmp_path / "active.json")
    for n in "abc":
        b.promote(n)
    b.move("c", -1)
    assert b.names == ["a", "c", "b"]
    b.move("a", -5)
    assert b.names == ["a", "c", "b"]
    b.move("b", 9)
    assert b.names == ["a", "c", "b"]
    b.move("a", 1)
    assert b.names == ["c", "a", "b"]


def test_save_and_load_roundtrip_including_demotions(tmp_path):
    path = tmp_path / "active.json"
    b = ActiveBucket(path)
    b.promote("a")
    b.promote("b")
    b.demote("b", now=700.0)
    b.save()
    again = ActiveBucket(path)
    assert again.names == ["a"]
    assert again.note_activity("b", 650.0) is False  # the demotion time survived


def test_missing_or_corrupt_file_means_an_empty_bucket(tmp_path):
    assert ActiveBucket(tmp_path / "nope.json").names == []
    bad = tmp_path / "bad.json"
    bad.write_text('{"order": ')
    assert ActiveBucket(bad).names == []
    odd = tmp_path / "odd.json"
    odd.write_text('{"order": "not a list", "demoted_at": 5}')
    assert ActiveBucket(odd).names == []


def test_a_manual_promotion_counts_from_when_it_was_made(tmp_path):
    b = ActiveBucket(tmp_path / "active.json")
    b.promote("a", now=5000.0)
    assert b.expire({"a": 1000.0}, now=8600.0) == []  # idle for hours, but pinned only 3600 s ago
    assert b.expire({"a": 1000.0}, now=8601.0) == ["a"]


def test_the_promotion_time_survives_a_restart(tmp_path):
    path = tmp_path / "active.json"
    b = ActiveBucket(path)
    b.promote("a", now=5000.0)
    b.save()
    assert ActiveBucket(path).expire({"a": 1000.0}, now=8600.0) == []


def test_save_leaves_another_process_temp_file_alone(tmp_path):
    path = tmp_path / "active.json"
    other = tmp_path / "active.json.tmp"
    other.write_text("someone else is mid-write")
    b = ActiveBucket(path)
    b.promote("a")
    b.save()
    assert other.read_text() == "someone else is mid-write"
    assert ActiveBucket(path).names == ["a"]


def test_save_does_not_rewrite_an_unchanged_bucket(tmp_path):
    path = tmp_path / "active.json"
    b = ActiveBucket(path)
    b.promote("a")
    b.save()
    path.unlink()
    b.save()  # nothing changed since the last save
    assert not path.exists()
