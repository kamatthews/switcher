import json

from switcher.slot import SlotState, read_committed


def test_outside_the_list_the_committed_agent_is_the_occupant(tmp_path):
    f = tmp_path / "committed.json"
    s = SlotState(f)
    s.sync("%2", list_focused=False)
    assert s.committed == "%2"
    assert json.loads(f.read_text()) == {"pane": "%2"}


def test_inside_the_list_sync_leaves_committed_alone(tmp_path):
    f = tmp_path / "committed.json"
    s = SlotState(f)
    s.sync("%2", list_focused=False)
    s.sync("%5", list_focused=True)
    assert s.committed == "%2"
    assert read_committed(f) == "%2"


def test_sync_writes_only_when_the_value_changes(tmp_path):
    f = tmp_path / "committed.json"
    s = SlotState(f)
    s.sync("%2", list_focused=False)
    f.unlink()
    s.sync("%2", list_focused=False)
    assert not f.exists()
    s.sync(None, list_focused=False)
    assert s.committed == "%2" and not f.exists()


def test_a_new_list_starts_from_the_file_left_by_the_last_one(tmp_path):
    f = tmp_path / "committed.json"
    SlotState(f).commit("%4")
    assert SlotState(f).committed == "%4"


def test_preview_is_none_when_the_pane_is_already_in_the_slot(tmp_path):
    s = SlotState(tmp_path / "committed.json")
    assert s.preview_target("%3", occupant="%3") is None
    assert s.preview_target("%3", occupant="%1") == "%3"
    assert s.preview_target("%3", occupant=None) == "%3"


def test_cancel_returns_the_committed_pane_or_none_when_it_is_gone(tmp_path):
    s = SlotState(tmp_path / "committed.json")
    s.commit("%3")
    assert s.cancel_target({"%1", "%3"}, occupant="%1") == "%3"
    assert s.cancel_target({"%1"}, occupant="%1") is None
    assert s.cancel_target({"%3"}, occupant="%3") is None  # already showing it


def test_cancel_with_nothing_committed_is_none(tmp_path):
    assert SlotState(tmp_path / "committed.json").cancel_target({"%1"}, occupant="%1") is None


def test_commit_writes_the_file_and_is_idempotent(tmp_path):
    f = tmp_path / "committed.json"
    s = SlotState(f)
    s.commit("%3")
    assert read_committed(f) == "%3"
    f.unlink()
    s.commit("%3")
    assert not f.exists()


def test_read_committed_of_a_missing_or_corrupt_file_is_none(tmp_path):
    f = tmp_path / "committed.json"
    assert read_committed(f) is None
    f.write_text("{not json")
    assert read_committed(f) is None
    f.write_text(json.dumps({"pane": 7}))
    assert read_committed(f) is None
    f.write_text(json.dumps(["%1"]))
    assert read_committed(f) is None
    f.write_text(json.dumps({"pane": "%12"}))
    assert read_committed(f) == "%12"
