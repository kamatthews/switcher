from switcher.review import ReviewMarks

NOW = 1_800_000_000.0


def test_a_turn_that_ends_while_you_are_elsewhere_waits_for_review_until_it_is_shown(tmp_path):
    marks = ReviewMarks(tmp_path / "review.json")
    assert marks.update({"a": "working"}, None, NOW) == set()
    assert marks.update({"a": "idle"}, None, NOW + 1) == {"a"}
    assert marks.update({"a": "idle"}, None, NOW + 2) == {"a"}  # still not looked at
    assert marks.update({"a": "idle"}, "a", NOW + 3) == set()  # shown in the slot, even as a preview
    assert marks.update({"a": "idle"}, None, NOW + 4) == set()  # and it stays seen


def test_a_turn_that_ends_on_screen_was_watched_so_it_never_waits_for_review(tmp_path):
    marks = ReviewMarks(tmp_path / "review.json")
    marks.update({"a": "working"}, "a", NOW)
    assert marks.update({"a": "idle"}, "a", NOW + 1) == set()


def test_an_agent_already_idle_when_first_seen_has_nothing_new_to_review(tmp_path):
    # So the first start, or an agent resumed after a reboot, does not flag everything at once.
    assert ReviewMarks(tmp_path / "review.json").update({"a": "idle", "b": "idle"}, None, NOW) == set()


def test_waiting_on_you_counts_as_mid_turn(tmp_path):
    marks = ReviewMarks(tmp_path / "review.json")
    marks.update({"a": "waiting"}, None, NOW)
    assert marks.update({"a": "idle"}, None, NOW + 1) == {"a"}


def test_a_new_turn_clears_the_mark_and_its_end_sets_it_again(tmp_path):
    marks = ReviewMarks(tmp_path / "review.json")
    marks.update({"a": "working"}, None, NOW)
    marks.update({"a": "idle"}, None, NOW + 1)
    assert marks.update({"a": "working"}, None, NOW + 2) == set()
    assert marks.update({"a": "idle"}, None, NOW + 3) == {"a"}


def test_the_marks_survive_a_list_restart(tmp_path):
    path = tmp_path / "review.json"
    first = ReviewMarks(path)
    first.update({"a": "working", "b": "idle"}, None, NOW)
    first.update({"a": "idle", "b": "idle"}, None, NOW + 1)
    first.save()
    assert ReviewMarks(path).update({"a": "idle", "b": "idle"}, None, NOW + 2) == {"a"}


def test_a_turn_that_ends_while_the_list_is_down_still_waits_for_review(tmp_path):
    path = tmp_path / "review.json"
    first = ReviewMarks(path)
    first.update({"a": "working"}, None, NOW)
    first.save()
    assert ReviewMarks(path).update({"a": "idle"}, None, NOW + 60) == {"a"}


def test_a_session_gone_for_a_day_is_forgotten_but_a_live_one_never_is(tmp_path):
    path = tmp_path / "review.json"
    marks = ReviewMarks(path)
    marks.update({"gone": "working", "live": "working"}, None, NOW)
    marks.update({"gone": "idle", "live": "idle"}, None, NOW + 1)
    marks.update({"live": "idle"}, None, NOW + 2 * 86400)
    marks.save()
    again = ReviewMarks(path)
    assert again.update({"live": "idle"}, None, NOW + 2 * 86400 + 1) == {"live"}
    assert again.update({"gone": "idle", "live": "idle"}, None, NOW + 2 * 86400 + 2) == {"live"}


def test_a_missing_or_damaged_file_starts_empty(tmp_path):
    path = tmp_path / "review.json"
    path.write_text("not json")
    assert ReviewMarks(path).update({"a": "idle"}, None, NOW) == set()
    path.write_text('{"a": "nonsense"}')
    assert ReviewMarks(path).update({"a": "idle"}, None, NOW) == set()


def test_save_writes_only_when_a_mark_changed(tmp_path):
    path = tmp_path / "review.json"
    marks = ReviewMarks(path)
    marks.update({"a": "idle"}, None, NOW)
    marks.save()
    assert not path.exists()
    marks.update({"a": "working"}, None, NOW + 1)
    marks.save()
    assert path.exists()


def test_marking_one_seen_clears_its_review(tmp_path):
    marks = ReviewMarks(tmp_path / "review.json")
    marks.update({"a": "working"}, None, NOW)
    marks.update({"a": "idle"}, None, NOW + 1)
    marks.seen("a")
    marks.seen("never-marked")
    assert marks.update({"a": "idle"}, None, NOW + 2) == set()


def test_a_long_held_mark_is_restamped_hourly_so_a_brief_absence_after_a_restart_does_not_drop_it(tmp_path):
    path = tmp_path / "review.json"
    marks = ReviewMarks(path)
    marks.update({"a": "working"}, None, NOW)
    marks.update({"a": "idle"}, None, NOW + 1)
    for minute in range(1, 121):  # the list ticks on, the agent still live and still not looked at
        marks.update({"a": "idle"}, None, NOW + 60 * minute)
        marks.save()
    again = ReviewMarks(path)
    again.update({}, None, NOW + 7200 + 23 * 3600)  # the list restarts before the agent's session file is back
    assert again.update({"a": "idle"}, None, NOW + 7200 + 23 * 3600 + 1) == {"a"}
