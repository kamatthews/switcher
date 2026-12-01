from helpers import NOW, FakeTmux, make_paths, pane, write_session

from switcher.ctl import demote_on_screen, focus_list, next_active, next_waiting, select
from switcher.state import Poller
from switcher.wake import WakeListener

ALIVE = lambda pid: True  # noqa: E731


def setup(tmp_path, specs, occupant=None, extra_panes=()):
    """specs: (name, status, age). Pane ids are %1.. in order; pids 1.. give the file order."""
    paths = make_paths(tmp_path)
    panes = [pane(f"%{i}", n) for i, (n, _, _) in enumerate(specs, 1)] + list(extra_panes)
    for i, (n, status, age) in enumerate(specs, 1):
        write_session(paths, i, n, f"%{i}", status=status, age=age)
    tmux = FakeTmux(panes, occupant=occupant)
    return Poller(paths, tmux, pid_alive=ALIVE, clock=lambda: NOW), tmux


def test_next_active_walks_forward_and_wraps(tmp_path):
    p, t = setup(tmp_path, [("a", "shell", 600), ("b", "shell", 600), ("c", "shell", 600)], occupant="%1")
    for _ in range(3):
        next_active(p, t, +1)
    assert t.swaps == ["%2", "%3", "%1"]
    assert t.focused == ["%2", "%3", "%1"]


def test_next_active_backward_wraps_to_the_end(tmp_path):
    p, t = setup(tmp_path, [("a", "shell", 600), ("b", "shell", 600), ("c", "shell", 600)], occupant="%1")
    next_active(p, t, -1)
    assert t.swaps == ["%3"]


def test_next_active_starts_at_the_first_when_the_slot_holds_no_active_session(tmp_path):
    p, t = setup(tmp_path, [("a", "shell", 600), ("b", "shell", 600), ("old", "shell", 9000)], occupant="%3")
    next_active(p, t, +1)
    assert t.swaps == ["%1"]


def test_a_dead_pane_is_skipped(tmp_path):
    p, t = setup(tmp_path, [("a", "shell", 600), ("b", "shell", 600), ("c", "shell", 600)], occupant="%1")
    t.gone = {"%2"}
    next_active(p, t, +1)
    assert t.swaps == ["%3"]


def test_with_nothing_active_the_slot_is_left_alone_and_a_message_is_shown(tmp_path):
    p, t = setup(tmp_path, [("old", "shell", 9000)], occupant="%1")
    next_active(p, t, +1)
    assert t.swaps == [] and t.messages == ["no active sessions"]


def test_every_active_pane_dead_leaves_the_slot_and_says_so(tmp_path):
    p, t = setup(tmp_path, [("a", "shell", 600), ("b", "shell", 600)], occupant="%9")
    t.gone = {"%1", "%2"}
    next_active(p, t, +1)
    assert t.swaps == [] and t.messages == ["no active sessions"]


def test_next_waiting_cycles_longest_waiting_first(tmp_path):
    p, t = setup(tmp_path, [("w-short", "waiting", 100), ("w-long", "waiting", 900), ("idle", "shell", 9000)])
    for _ in range(3):
        next_waiting(p, t)
    assert t.swaps == ["%2", "%1", "%2"]


def test_next_waiting_with_nobody_waiting_shows_a_message(tmp_path):
    p, t = setup(tmp_path, [("a", "shell", 600)])
    next_waiting(p, t)
    assert t.swaps == [] and t.messages == ["nothing waiting or to review"]


def test_select_shows_a_known_session_and_refuses_an_unknown_one(tmp_path):
    p, t = setup(tmp_path, [("a", "shell", 600), ("b", "shell", 9000)], occupant="%1")
    assert select(p, t, "b") is True
    assert t.swaps == ["%2"] and t.focused == ["%2"]
    assert select(p, t, "nope") is False


def test_focus_list_focuses_the_list_pane(tmp_path):
    p, t = setup(tmp_path, [("a", "shell", 600)], extra_panes=[pane("%7", "", window="ui", role="list")])
    t.list_focused = False
    focus_list(t, "sw", p.paths.wake_socket)
    assert t.focused == ["%7"]


def test_chords_count_from_the_committed_agent_not_the_preview(tmp_path):
    # %3 is only being previewed in the slot; the agent you were last in is %1.
    p, t = setup(tmp_path, [("a", "shell", 600), ("b", "shell", 600), ("c", "shell", 600), ("d", "shell", 600)],
                 occupant="%3")
    next_active(p, t, +1, base="%1")
    assert t.swaps == ["%2"]
    next_active(p, t, -1, base="%1")
    assert t.swaps == ["%2", "%4"]


def test_a_base_that_matches_no_row_behaves_as_if_there_were_none(tmp_path):
    p, t = setup(tmp_path, [("a", "shell", 600), ("b", "shell", 600), ("c", "shell", 600)], occupant="%1")
    next_active(p, t, +1, base="%99")
    assert t.swaps == ["%2"]
    next_active(p, t, +1, base=None)
    assert t.swaps == ["%2", "%3"]


def test_next_waiting_counts_from_the_committed_agent(tmp_path):
    p, t = setup(tmp_path, [("w1", "waiting", 900), ("w2", "waiting", 500), ("w3", "waiting", 100)], occupant="%3")
    next_waiting(p, t, base="%1")
    assert t.swaps == ["%2"]


def test_a_chord_commits_the_agent_it_showed_so_the_next_chord_counts_from_it(tmp_path):
    from switcher.slot import read_committed

    p, t = setup(tmp_path, [("a", "shell", 600), ("b", "shell", 600), ("c", "shell", 600)], occupant="%1")
    next_active(p, t, +1, base=read_committed(p.paths.committed_file))
    assert read_committed(p.paths.committed_file) == "%2"
    next_active(p, t, +1, base=read_committed(p.paths.committed_file))  # straight away, before any list has run
    assert t.swaps == ["%2", "%3"]


def test_a_chord_still_shows_the_agent_when_the_committed_file_cannot_be_written(tmp_path):
    import dataclasses

    p, t = setup(tmp_path, [("a", "shell", 600), ("b", "shell", 600)], occupant="%1")
    (tmp_path / "blocker").write_text("")
    p.paths = dataclasses.replace(p.paths, committed_file=tmp_path / "blocker" / "committed.json")
    next_active(p, t, +1)
    assert t.swaps == ["%2"] and t.focused == ["%2"]


LIST_PANE = pane("%7", "", window="ui", role="list")


def demote_with_list(p, t):
    """Press the demote chord with a list listening; what the list was asked, and the slot's swaps."""
    listener = WakeListener(p.paths.wake_socket)
    try:
        demote_on_screen(p, t, p.paths.wake_socket)
        return listener.take()
    finally:
        listener.close()


def test_the_demote_chord_asks_the_list_to_demote_the_agent_on_screen_and_shows_the_next_active_one(tmp_path):
    p, t = setup(tmp_path, [("a", "shell", 600), ("b", "shell", 600), ("c", "shell", 600)], occupant="%1",
                 extra_panes=[LIST_PANE])
    t.list_focused = False
    assert demote_with_list(p, t) == ["demote a"]
    assert t.swaps == ["%2"] and t.focused == ["%2"]


def test_demoting_the_last_active_agent_shows_the_one_above_it(tmp_path):
    p, t = setup(tmp_path, [("a", "shell", 600), ("b", "shell", 600), ("c", "shell", 600)], occupant="%3",
                 extra_panes=[LIST_PANE])
    t.list_focused = False
    assert demote_with_list(p, t) == ["demote c"]
    assert t.swaps == ["%2"]


def test_demoting_the_only_active_agent_leaves_it_on_screen(tmp_path):
    p, t = setup(tmp_path, [("a", "shell", 600), ("old", "shell", 9000)], occupant="%1", extra_panes=[LIST_PANE])
    t.list_focused = False
    assert demote_with_list(p, t) == ["demote a"]
    assert t.swaps == []


def test_the_demote_chord_on_an_agent_outside_active_only_says_so(tmp_path):
    p, t = setup(tmp_path, [("a", "shell", 600), ("old", "shell", 9000)], occupant="%2", extra_panes=[LIST_PANE])
    t.list_focused = False
    assert demote_with_list(p, t) == []
    assert t.swaps == [] and t.messages == ["old is not in Active"]


def test_the_demote_chord_in_the_list_demotes_the_highlighted_agent_like_d(tmp_path):
    p, t = setup(tmp_path, [("a", "shell", 600), ("b", "shell", 600)], occupant="%2", extra_panes=[LIST_PANE])
    assert demote_with_list(p, t) == ["demote"]
    assert t.swaps == []


def test_the_demote_chord_with_no_list_running_changes_nothing_and_says_so(tmp_path):
    p, t = setup(tmp_path, [("a", "shell", 600), ("b", "shell", 600)], occupant="%1", extra_panes=[LIST_PANE])
    t.list_focused = False
    demote_on_screen(p, t, p.paths.wake_socket)
    assert t.swaps == [] and t.messages == ["the switcher list is not running"]


def test_next_waiting_also_visits_agents_ready_for_review_after_every_waiting_one(tmp_path):
    p, t = setup(tmp_path, [("w", "waiting", 100), ("r-old", "busy", 900), ("r-new", "busy", 300), ("done", "shell", 50)])
    p.refresh(NOW)  # seen mid-turn
    write_session(p.paths, 2, "r-old", "%2", age=200.0)  # finished first, so it has waited longest
    write_session(p.paths, 3, "r-new", "%3", age=50.0)
    for _ in range(4):
        next_waiting(p, t)
    assert t.swaps == ["%1", "%2", "%3", "%1"]  # needs input first, then longest ready first; never the done one
