from dataclasses import replace
from pathlib import Path

from helpers import NOW, FakeTmux, bridge_line, make_paths, pane, write_session

from switcher.state import Poller, default_paths

ALIVE = lambda pid: True  # noqa: E731


def names(rows):
    return [r.session.name for r in rows]


def poller(tmp_path, panes, **kw):
    paths = make_paths(tmp_path)
    return paths, Poller(paths, FakeTmux(panes, **kw), pid_alive=ALIVE)


def test_only_sessions_with_a_pane_in_the_switcher_session_are_listed(tmp_path):
    paths, p = poller(tmp_path, [pane("%1", "a")])
    write_session(paths, 1, "a", "%1")
    write_session(paths, 2, "elsewhere", "%9")  # a Ghostty-tab session, not in the switcher
    snap = p.refresh(NOW)
    assert names(snap.roster) == ["a"] and snap.active == []


def test_a_session_in_another_tmux_session_is_not_adopted_even_if_its_pane_id_matches(tmp_path):
    # Pane ids are only unique within one tmux server, so a second server can hand out %1 as well.
    paths, p = poller(tmp_path, [pane("%1", "a")])
    write_session(paths, 1, "a", "%1")
    write_session(paths, 2, "foreign", "%1", tmux_session="dev")
    assert names(p.refresh(NOW).roster) == ["a"]


def test_recent_activity_promotes_and_old_idleness_does_not(tmp_path):
    paths, p = poller(tmp_path, [pane("%1", "fresh"), pane("%2", "stale")])
    write_session(paths, 1, "fresh", "%1", age=600.0)
    write_session(paths, 2, "stale", "%2", age=7200.0)
    snap = p.refresh(NOW)
    assert names(snap.active) == ["fresh"] and names(snap.roster) == ["stale"]


def test_a_session_busy_for_two_hours_stays_in_active(tmp_path):
    paths, p = poller(tmp_path, [pane("%1", "long")])
    write_session(paths, 1, "long", "%1", status="busy", age=7200.0)
    assert names(p.refresh(NOW).active) == ["long"]
    assert names(p.refresh(NOW + 60).active) == ["long"]


def test_an_idle_session_leaves_active_after_an_hour(tmp_path):
    paths, p = poller(tmp_path, [pane("%1", "a")])
    write_session(paths, 1, "a", "%1", age=600.0)
    assert names(p.refresh(NOW).active) == ["a"]
    assert p.refresh(NOW + 3000).active != []  # 600 + 3000 = 3600 s idle: not yet
    assert p.refresh(NOW + 3100).active == []


def test_a_manual_demotion_sticks_until_the_session_does_something_new(tmp_path):
    paths, p = poller(tmp_path, [pane("%1", "a")])
    write_session(paths, 1, "a", "%1", age=600.0)
    p.refresh(NOW)
    p.bucket.demote("a", NOW + 1)
    assert p.refresh(NOW + 2).active == []
    write_session(paths, 1, "a", "%1", status="busy", age=-10.0)  # a status change after the demotion
    assert names(p.refresh(NOW + 20).active) == ["a"]


def test_pinning_a_session_idle_for_hours_keeps_it_for_an_hour(tmp_path):
    paths, p = poller(tmp_path, [pane("%1", "old")])
    write_session(paths, 1, "old", "%1", age=7200.0)
    assert p.refresh(NOW).active == []
    p.bucket.promote("old", now=NOW)  # what the p key does
    assert names(p.refresh(NOW + 1).active) == ["old"]
    assert p.refresh(NOW + 3601).active == []


def test_a_poller_that_is_not_persisting_never_writes_the_bucket_file(tmp_path):
    # The chord commands use one of these, so only the list ever writes the file.
    paths = make_paths(tmp_path)
    p = Poller(paths, FakeTmux([pane("%1", "a")]), pid_alive=ALIVE, persist=False)
    write_session(paths, 1, "a", "%1", age=60.0)
    assert names(p.refresh(NOW).active) == ["a"]
    assert not paths.active_file.exists()


def test_a_bridge_message_promotes_sender_and_recipient(tmp_path):
    paths, p = poller(tmp_path, [pane("%1", "a"), pane("%2", "b"), pane("%3", "c")])
    for i, n in enumerate("abc", 1):
        write_session(paths, i, n, f"%{i}", age=7200.0)
    paths.bridge_log.write_text(bridge_line(NOW - 120, "a", "b"))
    assert sorted(names(p.refresh(NOW).active)) == ["a", "b"]


def test_the_bucket_survives_a_restart(tmp_path):
    paths, p = poller(tmp_path, [pane("%1", "a")])
    write_session(paths, 1, "a", "%1", age=600.0)
    p.refresh(NOW)
    again = Poller(paths, FakeTmux([pane("%1", "a")]), pid_alive=ALIVE)
    assert again.bucket.names == ["a"]


def test_missing_directories_do_not_break_a_refresh(tmp_path):
    nowhere = replace(make_paths(tmp_path), sessions_dir=tmp_path / "nope", status_dir=tmp_path / "nada")
    snap = Poller(nowhere, FakeTmux([]), pid_alive=ALIVE).refresh(NOW)
    assert snap.active == [] and snap.roster == []


def test_a_session_with_no_status_file_yet_shows_placeholders_not_a_crash(tmp_path):
    paths, p = poller(tmp_path, [pane("%1", "a")])
    write_session(paths, 1, "a", "%1", model=None)
    [row] = p.refresh(NOW).roster
    assert (row.model, row.ctx) == ("?", "--")


def test_a_pane_with_no_session_file_still_gets_a_row(tmp_path):
    trust = "Quick safety check: trust this folder?"
    _, p = poller(tmp_path, [pane("%1", "new-one"), pane("%2", "booting"), pane("%3", "", role="list")],
                  screens={"%1": trust, "%2": "starting…"})
    snap = p.refresh(NOW)
    assert {r.session.name: r.state for r in snap.roster} == {"new-one": "waiting", "booting": "idle"}


def test_the_slot_occupant_is_reported(tmp_path):
    paths, p = poller(tmp_path, [pane("%1", "a")], occupant="%1")
    write_session(paths, 1, "a", "%1")
    assert p.refresh(NOW).slot_name == "a"


def test_default_paths_under_the_state_dir_put_the_new_files_inside_it(tmp_path):
    paths = default_paths({"SWITCHER_STATE_DIR": str(tmp_path), "XDG_RUNTIME_DIR": "/run/user/1"})
    assert paths.prefs_file == tmp_path / "prefs.json"
    assert paths.wake_socket == tmp_path / "wake.sock"
    assert paths.committed_file == tmp_path / "committed.json"


def test_default_paths_use_the_runtime_dir_for_the_socket(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))  # what Path.home() reads on Windows
    paths = default_paths({"XDG_RUNTIME_DIR": "/run/user/1000", "SESSION_NAME": "sw"})
    cache = tmp_path / ".cache" / "blur-agents"
    assert paths.prefs_file == cache / "prefs.json"
    assert paths.wake_socket == Path("/run/user/1000/blur-switcher-sw.sock")
    assert paths.committed_file == cache / "committed-sw.json"


def test_default_paths_fall_back_to_the_cache_dir_without_a_runtime_dir(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))  # what Path.home() reads on Windows
    paths = default_paths({})
    assert paths.wake_socket == tmp_path / ".cache" / "blur-agents" / "switcher.sock"
    assert paths.committed_file == tmp_path / ".cache" / "blur-agents" / "committed-switcher.json"


def test_an_agent_that_finishes_off_screen_is_ready_for_review_until_it_is_shown(tmp_path):
    paths, p = poller(tmp_path, [pane("%1", "a"), pane("%2", "b")], occupant="%2")
    write_session(paths, 1, "a", "%1", status="busy", age=60.0)
    write_session(paths, 2, "b", "%2", age=60.0)
    assert {r.session.name: r.state for r in p.refresh(NOW).active} == {"a": "working", "b": "idle"}
    write_session(paths, 1, "a", "%1", age=30.0)
    first = {r.session.name: r.state for r in p.refresh(NOW).active}
    p._tmux._occupant = "%1"
    shown = {r.session.name: r.state for r in p.refresh(NOW).active}
    assert first == {"a": "review", "b": "idle"} and shown == {"a": "idle", "b": "idle"}


def test_only_the_list_saves_the_review_marks(tmp_path):
    paths = make_paths(tmp_path)
    write_session(paths, 1, "a", "%1", status="busy", age=60.0)
    Poller(paths, FakeTmux([pane("%1", "a")]), pid_alive=ALIVE, persist=False).refresh(NOW)
    assert not paths.review_file.exists()
    Poller(paths, FakeTmux([pane("%1", "a")]), pid_alive=ALIVE).refresh(NOW)
    assert paths.review_file.exists()


def _asleep(paths, name, pane_since=NOW - 900):
    from switcher.sleep import SleepRecord, SleepStore
    store = SleepStore(paths.sleep_dir, paths.bridge_sessions_dir)
    store.write(SleepRecord(name, f"sid-{name}", pane_since, f"/w/{name}", "claude", 5), "screen")
    return store


def test_poller_shows_sleeper_as_asleep(tmp_path):
    paths, p = poller(tmp_path, [pane("%1", "a"), pane("%2", "z")])
    write_session(paths, 1, "a", "%1")
    _asleep(paths, "z")
    rows = {r.session.name: r for r in p.refresh(NOW).roster}
    assert rows["z"].state == "asleep" and rows["z"].session.session_id == "sid-z" and rows["z"].session.pid == 0
    assert rows["z"].since == 900
    assert rows["a"].state == "idle"


def test_poller_drops_record_without_pane(tmp_path):
    paths = make_paths(tmp_path)
    fake = FakeTmux([pane("%1", "a"), pane("%2", "gone")])
    p = Poller(paths, fake, pid_alive=ALIVE)
    store = _asleep(paths, "gone")
    _asleep(paths, "not-yet")  # up starts the list before the stand-ins; a record whose pane never showed up stays
    p.refresh(NOW)
    assert store.names() == {"gone", "not-yet"}
    fake._panes = [pane("%1", "a")]  # the stand-in pane was killed by hand
    p.refresh(NOW + 1)
    assert store.names() == {"not-yet"}
    assert sorted(f.name for f in paths.bridge_sessions_dir.iterdir()) == ["sid-not-yet.asleep"]


def test_poller_collects_ask_wakes_only(tmp_path):
    import json
    paths, p = poller(tmp_path, [pane("%1", "a"), pane("%2", "sub-1"), pane("%3", "z")])
    write_session(paths, 1, "a", "%1")
    _asleep(paths, "sub-1")
    _asleep(paths, "z")
    p.refresh(NOW)

    def send(intent, to, **extra):
        rec = json.loads(bridge_line(NOW + 1, "a", to))
        with paths.bridge_log.open("a") as f:
            f.write(json.dumps({**rec, "intent": intent, **extra}) + "\n")

    send("FYI", "z")
    p.refresh(NOW + 2)
    assert p.pending_wakes == set()
    send("ASK", "z")
    p.refresh(NOW + 3)
    assert p.pending_wakes == {"z"}
    send("FYI", "sub-1", wake="w-1")
    p.refresh(NOW + 4)
    assert p.pending_wakes == {"z", "sub-1"}


def test_poller_offers_sleeps_only_when_enabled(tmp_path):
    paths = make_paths(tmp_path)
    write_session(paths, 1, "a", "%1", age=7200.0)
    quiet = Poller(paths, FakeTmux([pane("%1", "a")]), pid_alive=ALIVE)
    quiet.refresh(NOW)
    assert quiet.pending_sleeps == []
    sleepy = Poller(paths, FakeTmux([pane("%1", "a")]), pid_alive=ALIVE, sleeps=True, blocking=lambda pid: False)
    sleepy.refresh(NOW)
    assert [s.name for s in sleepy.pending_sleeps] == ["a"]
    sleepy.refresh(NOW + 30)  # the check runs at most once a minute
    assert sleepy.pending_sleeps == []
    sleepy.refresh(NOW + 61)
    assert [s.name for s in sleepy.pending_sleeps] == ["a"]


def test_ask_that_lands_while_falling_asleep_still_wakes(tmp_path):
    import json

    from switcher.sleep import SleepRecord, SleepStore
    paths, p = poller(tmp_path, [pane("%1", "a"), pane("%3", "z")])
    write_session(paths, 1, "a", "%1")
    write_session(paths, 3, "z", "%3")  # z still has its Claude: the ask is read before it goes to sleep
    p.refresh(NOW)
    rec = json.loads(bridge_line(NOW + 5, "a", "z"))
    with paths.bridge_log.open("a") as f:
        f.write(json.dumps({**rec, "intent": "ASK"}) + "\n")
    p.refresh(NOW + 6)
    assert p.pending_wakes == set()
    (paths.sessions_dir / "3.json").unlink()  # z's Claude ended before it saw the ask
    store = SleepStore(paths.sleep_dir, paths.bridge_sessions_dir)
    store.write(SleepRecord("z", "sid-z", NOW + 8, "/w/z", "claude", 3, idle_since=NOW - 7200), "")
    p.refresh(NOW + 9)
    assert p.pending_wakes == {"z"}


def test_ask_answered_before_sleeping_does_not_wake(tmp_path):
    import json

    from switcher.sleep import SleepRecord, SleepStore
    paths, p = poller(tmp_path, [pane("%1", "a"), pane("%3", "z")])
    write_session(paths, 1, "a", "%1")
    rec = json.loads(bridge_line(NOW - 1000, "a", "z"))  # z answered it: it went idle after the ask, at NOW - 500
    paths.bridge_log.write_text(json.dumps({**rec, "intent": "ASK"}) + "\n")
    SleepStore(paths.sleep_dir, paths.bridge_sessions_dir).write(
        SleepRecord("z", "sid-z", NOW - 300, "/w/z", "claude", 3, idle_since=NOW - 500), "")
    p.refresh(NOW)
    assert p.pending_wakes == set()


def test_wake_notice_wakes_its_addressee_whatever_the_id(tmp_path):
    import json
    paths, p = poller(tmp_path, [pane("%1", "a"), pane("%3", "z")])
    write_session(paths, 1, "a", "%1")
    _asleep(paths, "z")
    p.refresh(NOW)
    rec = json.loads(bridge_line(NOW + 1, "bridge", "z"))  # bridge 0.4 puts the subscription id here, not a name
    with paths.bridge_log.open("a") as f:
        f.write(json.dumps({**rec, "intent": "FYI", "wake": "w-7f3a"}) + "\n")
    p.refresh(NOW + 2)
    assert p.pending_wakes == {"z"}


def test_a_tmux_hiccup_does_not_forget_sleepers(tmp_path):
    paths = make_paths(tmp_path)
    fake = FakeTmux([pane("%1", "a"), pane("%2", "z")])
    p = Poller(paths, fake, pid_alive=ALIVE)
    store = _asleep(paths, "z")
    p.refresh(NOW)
    fake._panes = []  # list-panes failed: Tmux.panes answers [] on any error
    p.refresh(NOW + 1)
    assert store.names() == {"z"}
