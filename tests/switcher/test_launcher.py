import os
import shutil
import subprocess
import time
import uuid

import pytest

from switcher.launcher import (adopt_session, add_session, agent_command, commands_from_env, down, outside_sessions,
                               refill_slot, remove_session, up)
from switcher.roster import Entry, Roster
from switcher.sessions import Session
from switcher.tmuxctl import Tmux

pytestmark = pytest.mark.skipif(shutil.which("tmux") is None or os.name == "nt",
                                reason="needs tmux and a POSIX shell (test_windows.py covers psmux)")

SESSION = "s"
DUMMY = "true"  # never a real agent: `true -n x --continue` succeeds and the pane drops to a shell


@pytest.fixture
def tmux():
    sock = f"sw-launch-{os.getpid()}-{uuid.uuid4().hex[:6]}"
    t = Tmux(socket=sock)
    yield t
    subprocess.run(["tmux", "-L", sock, "kill-session", "-t", SESSION], capture_output=True)
    try:
        os.unlink(f"/tmp/tmux-{os.getuid()}/{sock}")
    except OSError:
        pass


def entries(tmp_path, *names, terminal=False):
    out = []
    for n in names:
        (tmp_path / n).mkdir(exist_ok=True)
        out.append(Entry(n, str(tmp_path / n), permissions="normal" if (terminal and n == "terminal-agents") else "bypass"))
    return out


def started(tmux, tmp_path, *names, terminal=False):
    roster = Roster(entries(tmp_path, *names, terminal=terminal))
    up(tmux, roster, SESSION, DUMMY, DUMMY, ui_command="sleep 600")
    return roster


def by_agent(tmux):
    return {p.agent: p for p in tmux.panes(SESSION) if p.agent}


def test_agent_command_has_three_exact_shapes():
    base, normal = "claude --dangerously-skip-permissions", "claude"
    assert agent_command(Entry("a", "~/a"), base, normal) == \
        "claude --dangerously-skip-permissions -n a --continue || claude --dangerously-skip-permissions -n a"
    assert agent_command(Entry("web-platform", "~/p", resume_by_name=True), base, normal) == \
        "claude --dangerously-skip-permissions -n web-platform --resume web-platform"
    assert agent_command(Entry("terminal-agents", "~/t", permissions="normal"), base, normal) == \
        "claude -n terminal-agents --continue || claude -n terminal-agents"


def test_agent_command_resumes_its_own_conversation_by_id_or_starts_it_under_that_id():
    # The first start has nothing to resume: --resume exits 1 ("No conversation found") and --session-id starts the
    # conversation under the id the roster already holds, so every later start finds exactly that one.
    e = Entry("pinewood", "~/l", session_id="2acdbb83-cad6-4412-9456-e2a0a7403cc9")
    c = "claude --dangerously-skip-permissions"
    assert agent_command(e, c, "claude") == (f"{c} -n pinewood --resume 2acdbb83-cad6-4412-9456-e2a0a7403cc9 || "
                                             f"{c} -n pinewood --session-id 2acdbb83-cad6-4412-9456-e2a0a7403cc9")


def test_commands_from_env_lets_one_dummy_override_both():
    assert commands_from_env({}) == ("claude --dangerously-skip-permissions", "claude")
    assert commands_from_env({"AGENT_CMD": "true"}) == ("true", "true")
    assert commands_from_env({"AGENT_CMD": "true", "TERMINAL_CMD": "echo"}) == ("true", "echo")


def test_up_loads_the_switcher_chords_and_turns_the_mouse_on_for_its_session(tmux, tmp_path):
    started(tmux, tmp_path, "alpha")
    keys = tmux.command("list-keys", "-T", "root")
    for key, action in [("C-M-S-Left", "prev-active"), ("C-M-S-Right", "next-active"),
                        ("C-M-S-Up", "next-waiting"), ("C-M-S-Down", "focus-list")]:
        line = next((l for l in keys.splitlines() if key in l.split()), "")
        assert f"switcher ctl {action}" in line, key
    assert tmux.command("show-options", "-v", "-t", SESSION, "mouse").strip() == "on"


def test_up_turns_focus_events_on_so_claude_shows_no_hint_about_it(tmux, tmp_path):
    # Switched off first, on a second session that keeps the server alive: a tmux.conf may already turn it on.
    tmux.command("new-session", "-d", "-s", "keep", "sleep 600", ";", "set-option", "-s", "focus-events", "off")
    try:
        started(tmux, tmp_path, "alpha")
        assert tmux.command("show-options", "-s", "-v", "focus-events").strip() == "on"
    finally:
        tmux.command("kill-session", "-t", "keep")


def test_up_marks_its_session_so_the_prefix_arrows_drive_the_switcher_only_there(tmux, tmp_path):
    started(tmux, tmp_path, "alpha")
    assert tmux.command("show-options", "-v", "-t", SESSION, "@switcher").strip() == "1"
    keys = tmux.command("list-keys", "-T", "prefix")
    for key, action, fallback in [("Left", "prev-active", "select-pane -L"), ("Right", "next-active", "select-pane -R"),
                                  ("Up", "next-waiting", "select-pane -U"), ("Down", "focus-list", "select-pane -D")]:
        line = next((l for l in keys.splitlines() if key in l.split()), "")
        assert f"switcher ctl {action}" in line and fallback in line, key
    root = tmux.command("list-keys", "-T", "root")
    for key, action in [("C-S-Left", "prev-active"), ("C-S-Right", "next-active"), ("C-S-Up", "next-waiting"),
                        ("C-S-Down", "focus-list")]:
        line = next((l for l in root.splitlines() if key in l.split()), "")
        assert f"switcher ctl {action}" in line and f"send-keys {key}" in line, key


def test_up_builds_the_ui_window_and_one_hidden_window_per_agent(tmux, tmp_path):
    started(tmux, tmp_path, "alpha", "beta", "gamma")
    panes = tmux.panes(SESSION)
    ui = [p for p in panes if p.window_name == "ui"]
    assert sorted(p.role for p in ui) == ["list", "placeholder"]  # the list pane and the slot placeholder
    assert set(by_agent(tmux)) == {"alpha", "beta", "gamma"}
    assert len({p.window_id for p in panes}) == 4  # ui plus three agent windows
    assert tmux.command("show-options", "-v", "-t", SESSION, "status").strip() == "off"
    assert tmux.slot_occupant(SESSION) is not None


def test_up_skips_an_agent_whose_folder_is_missing_and_says_so(tmux, tmp_path):
    roster = Roster([*entries(tmp_path, "alpha"), Entry("lost", str(tmp_path / "nowhere"))])
    warnings = up(tmux, roster, SESSION, DUMMY, DUMMY, ui_command="sleep 600")
    assert set(by_agent(tmux)) == {"alpha"}
    assert len(warnings) == 1 and "lost" in warnings[0]


def test_up_skips_an_agent_already_live_outside_the_session_so_it_is_never_forked(tmux, tmp_path):
    # `--continue` would open the running agent's conversation a second time, which forks it.
    roster = Roster(entries(tmp_path, "alpha", "terminal-agents", "beta"))
    warnings = up(tmux, roster, SESSION, DUMMY, DUMMY, ui_command="sleep 600",
                  live_sessions=[live("terminal-agents", "/elsewhere")])
    assert set(by_agent(tmux)) == {"alpha", "beta"}
    assert len(warnings) == 1 and "terminal-agents" in warnings[0] and "already running" in warnings[0]


def test_up_skips_an_agent_whose_folder_has_a_live_claude_under_another_name(tmux, tmp_path):
    roster = Roster(entries(tmp_path, "alpha", "beta"))
    warnings = up(tmux, roster, SESSION, DUMMY, DUMMY, ui_command="sleep 600",
                  live_sessions=[live("renamed", str(tmp_path / "beta"))])
    assert set(by_agent(tmux)) == {"alpha"}
    assert len(warnings) == 1 and "beta" in warnings[0]


def test_up_does_not_count_a_live_session_that_is_already_inside_the_switcher(tmux, tmp_path):
    roster = started(tmux, tmp_path, "alpha", "terminal-agents", terminal=True)
    kept = by_agent(tmux)["terminal-agents"].pane_id
    down(tmux, SESSION, keep_terminal=True, own_pane=kept)
    warnings = up(tmux, roster, SESSION, DUMMY, DUMMY, ui_command="sleep 600",
                  live_sessions=[live("terminal-agents", "/elsewhere", pane_id=kept)])
    assert warnings == [] and set(by_agent(tmux)) == {"alpha", "terminal-agents"}


def test_up_refuses_when_the_session_already_exists(tmux, tmp_path):
    roster = started(tmux, tmp_path, "alpha")
    with pytest.raises(ValueError, match="already running"):
        up(tmux, roster, SESSION, DUMMY, DUMMY, ui_command="sleep 600")


def test_down_kills_the_whole_session(tmux, tmp_path):
    started(tmux, tmp_path, "alpha", "beta")
    down(tmux, SESSION, keep_terminal=False, own_pane=None)
    assert tmux.panes(SESSION) == []


def test_down_keep_terminal_leaves_only_the_terminal_pane(tmux, tmp_path):
    started(tmux, tmp_path, "alpha", "terminal-agents", terminal=True)
    keep = by_agent(tmux)["terminal-agents"].pane_id
    down(tmux, SESSION, keep_terminal=True, own_pane=keep)
    assert [p.pane_id for p in tmux.panes(SESSION)] == [keep]


def test_down_from_the_terminal_pane_without_the_flag_refuses_and_kills_nothing(tmux, tmp_path):
    started(tmux, tmp_path, "alpha", "terminal-agents", terminal=True)
    before = {p.pane_id for p in tmux.panes(SESSION)}
    with pytest.raises(ValueError, match="terminal agent"):
        down(tmux, SESSION, keep_terminal=False, own_pane=by_agent(tmux)["terminal-agents"].pane_id)
    assert {p.pane_id for p in tmux.panes(SESSION)} == before


def test_add_session_starts_a_window_and_records_the_entry(tmux, tmp_path):
    roster = started(tmux, tmp_path, "alpha")
    (tmp_path / "newbie").mkdir()
    add_session(tmux, roster, SESSION, Entry("newbie", str(tmp_path / "newbie")), DUMMY, DUMMY, live_sessions=[])
    assert "newbie" in by_agent(tmux)
    assert [e.name for e in roster.entries] == ["alpha", "newbie"]


def live(name, cwd, pane_id=None) -> Session:
    return Session(f"sid-{name}", name, 4242, cwd, pane_id, "shell", 0.0, 0.0, None, None)


def test_add_session_gives_a_new_agent_its_own_conversation_id(tmux, tmp_path):
    # --continue would open the newest conversation stored for the folder, which can be another agent's entirely.
    import uuid as uuid_
    roster = started(tmux, tmp_path, "alpha")
    (tmp_path / "proj").mkdir()
    add_session(tmux, roster, SESSION, Entry("proj", str(tmp_path / "proj")), DUMMY, DUMMY, live_sessions=[])
    sid = roster.entries[-1].session_id
    assert sid and str(uuid_.UUID(sid)) == sid


def test_add_session_starts_beside_a_claude_already_running_in_the_folder(tmux, tmp_path):
    # With its own conversation id the new agent cannot open the running one's conversation, so nothing is in the way.
    roster = started(tmux, tmp_path, "alpha")
    (tmp_path / "proj").mkdir()
    add_session(tmux, roster, SESSION, Entry("proj", str(tmp_path / "proj")), DUMMY, DUMMY,
                live_sessions=[live("something", str(tmp_path / "proj"))])
    assert "proj" in by_agent(tmux)


def test_add_session_shares_a_folder_with_an_agent_that_has_its_own_conversation_id(tmux, tmp_path):
    roster = started(tmux, tmp_path, "alpha")
    (tmp_path / "proj").mkdir()
    add_session(tmux, roster, SESSION, Entry("first", str(tmp_path / "proj")), DUMMY, DUMMY, live_sessions=[])
    add_session(tmux, roster, SESSION, Entry("second", str(tmp_path / "proj")), DUMMY, DUMMY, live_sessions=[])
    assert {"first", "second"} <= set(by_agent(tmux))


def test_add_session_refuses_a_name_already_live_elsewhere_and_a_missing_folder(tmux, tmp_path):
    roster = started(tmux, tmp_path, "alpha")
    (tmp_path / "proj").mkdir()
    with pytest.raises(ValueError, match="a Claude session named proj is already running outside the switcher"):
        add_session(tmux, roster, SESSION, Entry("proj", str(tmp_path / "proj")), DUMMY, DUMMY,
                    live_sessions=[live("proj", "/elsewhere")])
    with pytest.raises(ValueError, match="not a folder"):
        add_session(tmux, roster, SESSION, Entry("ghost", str(tmp_path / "ghost")), DUMMY, DUMMY, live_sessions=[])


def test_add_session_refuses_a_folder_another_roster_agent_already_uses(tmux, tmp_path):
    roster = started(tmux, tmp_path, "alpha")
    before = {p.window_id for p in tmux.panes(SESSION)}
    with pytest.raises(ValueError, match="already used by alpha"):
        add_session(tmux, roster, SESSION, Entry("twin", str(tmp_path / "alpha")), DUMMY, DUMMY, live_sessions=[])
    assert [e.name for e in roster.entries] == ["alpha"]
    assert {p.window_id for p in tmux.panes(SESSION)} == before


def test_up_after_down_keep_terminal_rebuilds_around_the_kept_pane(tmux, tmp_path):
    roster = started(tmux, tmp_path, "alpha", "terminal-agents", terminal=True)
    kept = by_agent(tmux)["terminal-agents"].pane_id
    down(tmux, SESSION, keep_terminal=True, own_pane=kept)
    up(tmux, roster, SESSION, DUMMY, DUMMY, ui_command="sleep 600")
    agents = by_agent(tmux)
    assert set(agents) == {"alpha", "terminal-agents"}
    assert agents["terminal-agents"].pane_id == kept  # the surviving agent is not started a second time
    assert sorted(p.role for p in tmux.panes(SESSION) if p.window_name == "ui") == ["list", "placeholder"]
    assert tmux.slot_occupant(SESSION) is not None


def test_up_rebuilds_when_the_kept_pane_was_sitting_in_the_slot(tmux, tmp_path):
    roster = started(tmux, tmp_path, "alpha", "terminal-agents", terminal=True)
    kept = by_agent(tmux)["terminal-agents"].pane_id
    assert tmux.swap_into_slot(SESSION, kept)
    down(tmux, SESSION, keep_terminal=True, own_pane=kept)
    up(tmux, roster, SESSION, DUMMY, DUMMY, ui_command="sleep 600")
    assert tmux.slot_occupant(SESSION) == kept
    assert "list" in [p.role for p in tmux.panes(SESSION)]
    assert set(by_agent(tmux)) == {"alpha", "terminal-agents"}


def test_remove_session_kills_its_pane_and_drops_the_entry(tmux, tmp_path):
    roster = started(tmux, tmp_path, "alpha", "beta")
    remove_session(tmux, roster, SESSION, "beta")
    assert set(by_agent(tmux)) == {"alpha"}
    assert [e.name for e in roster.entries] == ["alpha"]
    with pytest.raises(KeyError):
        remove_session(tmux, roster, SESSION, "beta")


def test_removing_the_session_in_the_slot_leaves_a_placeholder_behind(tmux, tmp_path):
    roster = started(tmux, tmp_path, "alpha", "beta")
    beta = by_agent(tmux)["beta"].pane_id
    assert tmux.swap_into_slot(SESSION, beta)
    remove_session(tmux, roster, SESSION, "beta")
    occupant = tmux.slot_occupant(SESSION)
    assert occupant is not None and occupant != beta
    assert sorted(p.role for p in tmux.panes(SESSION) if p.window_name == "ui") == ["list", "placeholder"]
    assert not refill_slot(tmux, SESSION, list_pane(tmux))  # nothing left for the list's tick to fill


def test_remove_refuses_the_pane_it_is_running_in(tmux, tmp_path):
    roster = started(tmux, tmp_path, "terminal-agents", terminal=True)
    mine = by_agent(tmux)["terminal-agents"].pane_id
    with pytest.raises(ValueError, match="own pane"):
        remove_session(tmux, roster, SESSION, "terminal-agents", own_pane=mine)
    assert "terminal-agents" in by_agent(tmux)


def outside(name, cwd, status="shell", pane_id=None, sid=None, background=False) -> Session:
    return Session(sid or f"2acdbb83-0000-0000-0000-{abs(hash(name)) % 10**12:012d}", name, 4242, cwd, pane_id, status,
                   0.0, 0.0, None, None, background=background)


def test_outside_sessions_leaves_out_the_switcher_panes_and_sorts_by_name():
    live_ = [outside("zed", "/z"), outside("in", "/i", pane_id="%3"), outside("abe", "/a", pane_id="%9")]
    assert [s.name for s in outside_sessions(live_, {"%3"})] == ["abe", "zed"]


def test_outside_sessions_leaves_out_a_copy_of_a_conversation_already_in_the_switcher():
    # Claude Code's background service relaunches a session it lost, so the same conversation can run twice.
    live_ = [outside("dcm", "/d", pane_id="%3", sid="same"), outside("dcm", "/d", sid="same", background=True),
             outside("other", "/o", sid="different")]
    assert [s.session_id for s in outside_sessions(live_, {"%3"})] == ["different"]


def test_adopt_stops_a_background_session_through_claude_not_with_a_signal(tmux, tmp_path):
    roster = started(tmux, tmp_path, "alpha")
    (tmp_path / "bg").mkdir()
    s = outside("bgthing", str(tmp_path / "bg"), background=True)
    signalled, stopped = [], []
    name = adopt_session(tmux, roster, SESSION, s, DUMMY, DUMMY, end=lambda pid: signalled.append(pid) or True,
                         end_background=lambda sid, pid: stopped.append((sid, pid)) or True)
    assert name == "bgthing" and signalled == [] and stopped == [(s.session_id, 4242)]


def test_adopt_adds_nothing_when_a_background_session_will_not_stop(tmux, tmp_path):
    roster = started(tmux, tmp_path, "alpha")
    (tmp_path / "bg").mkdir()
    with pytest.raises(ValueError, match="could not end"):
        adopt_session(tmux, roster, SESSION, outside("bgthing", str(tmp_path / "bg"), background=True), DUMMY, DUMMY,
                      end=lambda pid: True, end_background=lambda sid, pid: False)
    assert [e.name for e in roster.entries] == ["alpha"]


def test_adopt_refuses_a_conversation_the_roster_already_has(tmux, tmp_path):
    roster = started(tmux, tmp_path, "alpha")
    (tmp_path / "p").mkdir()
    roster.add(Entry("first", str(tmp_path / "elsewhere"), session_id="same-convo"))
    with pytest.raises(ValueError, match="already in the switcher as first"):
        adopt_session(tmux, roster, SESSION, outside("second", str(tmp_path / "p"), sid="same-convo"), DUMMY, DUMMY,
                      end=lambda pid: pytest.fail("checked before ending anything"))


def test_adopt_ends_the_outside_copy_then_starts_its_conversation_by_id(tmux, tmp_path):
    roster = started(tmux, tmp_path, "alpha")
    (tmp_path / "lull").mkdir()
    s = outside("pinewood-d9", str(tmp_path / "lull"))
    ended = []
    name = adopt_session(tmux, roster, SESSION, s, DUMMY, DUMMY, end=lambda pid: ended.append(pid) or True)
    assert name == "pinewood-d9" and ended == [4242]
    assert "pinewood-d9" in by_agent(tmux)
    assert roster.entries[-1] == Entry("pinewood-d9", str(tmp_path / "lull"), session_id=s.session_id)


def test_adopt_adds_nothing_when_the_outside_copy_will_not_end(tmux, tmp_path):
    roster = started(tmux, tmp_path, "alpha")
    before = {p.window_id for p in tmux.panes(SESSION)}
    with pytest.raises(ValueError, match="could not end"):
        adopt_session(tmux, roster, SESSION, outside("stuck", str(tmp_path)), DUMMY, DUMMY, end=lambda pid: False)
    assert [e.name for e in roster.entries] == ["alpha"]
    assert {p.window_id for p in tmux.panes(SESSION)} == before


@pytest.mark.parametrize("name, folder", [
    ("alpha", "elsewhere"),  # the name is already in the roster
    ("twin", "alpha"),  # alpha --continues in that folder and would pick this conversation up
    ("ghost", "ghost"),  # the folder is gone
])
def test_adopt_checks_everything_before_ending_the_outside_copy(tmux, tmp_path, name, folder):
    roster = started(tmux, tmp_path, "alpha")
    (tmp_path / "elsewhere").mkdir()
    ended = []
    with pytest.raises(ValueError):
        adopt_session(tmux, roster, SESSION, outside(name, str(tmp_path / folder)), DUMMY, DUMMY,
                      end=lambda pid: ended.append(pid) or True)
    assert ended == [] and [e.name for e in roster.entries] == ["alpha"]


def test_adopt_turns_a_title_with_spaces_into_a_name_safe_for_the_shell(tmux, tmp_path):
    roster = started(tmux, tmp_path, "alpha")
    (tmp_path / "p").mkdir()
    name = adopt_session(tmux, roster, SESSION, outside("My big thing!", str(tmp_path / "p")), DUMMY, DUMMY,
                         end=lambda pid: True)
    assert name == "My-big-thing"


def _size(tmux, pane_id):
    return tmux.command("display-message", "-p", "-t", pane_id, "#{pane_width} #{pane_height}").strip()


def _assert_agents_match_slot(tmux):
    slot = _size(tmux, tmux.slot_occupant(SESSION))
    sizes = {name: _size(tmux, p.pane_id) for name, p in by_agent(tmux).items()}
    assert sizes and all(s == slot for s in sizes.values()), (slot, sizes)


def test_up_sizes_every_agent_window_like_the_slot(tmux, tmp_path):
    started(tmux, tmp_path, "alpha", "beta")
    _assert_agents_match_slot(tmux)


def test_add_session_sizes_the_new_window_like_the_slot(tmux, tmp_path):
    roster = started(tmux, tmp_path, "alpha")
    (tmp_path / "newbie").mkdir()
    add_session(tmux, roster, SESSION, Entry("newbie", str(tmp_path / "newbie")), DUMMY, DUMMY, live_sessions=[])
    _assert_agents_match_slot(tmux)


def test_adopt_sizes_the_new_window_like_the_slot(tmux, tmp_path):
    roster = started(tmux, tmp_path, "alpha")
    (tmp_path / "lull").mkdir()
    adopt_session(tmux, roster, SESSION, outside("lull", str(tmp_path / "lull")), DUMMY, DUMMY, end=lambda pid: True)
    _assert_agents_match_slot(tmux)


def test_adopt_and_add_record_the_group(tmux, tmp_path):
    roster = started(tmux, tmp_path, "alpha")
    (tmp_path / "newbie").mkdir()
    add_session(tmux, roster, SESSION, Entry("newbie", str(tmp_path / "newbie")), DUMMY, DUMMY, live_sessions=[],
                group="DEV")
    (tmp_path / "lull").mkdir()
    adopt_session(tmux, roster, SESSION, outside("pinewood-d9", str(tmp_path / "lull")), DUMMY, DUMMY,
                  end=lambda pid: True, group="OPS")
    assert {e.name: e.group for e in roster.entries} == {"alpha": None, "newbie": "DEV", "pinewood-d9": "OPS"}


def list_pane(tmux):
    return next(p.pane_id for p in tmux.panes(SESSION) if p.role == "list")


def alive(tmux, pane_id):
    return pane_id in {p.pane_id for p in tmux.panes(SESSION)}


def test_refill_slot_puts_a_placeholder_back_when_the_slot_pane_has_exited(tmux, tmp_path):
    started(tmux, tmp_path, "alpha")
    lst = list_pane(tmux)
    tmux.command("kill-pane", "-t", tmux.slot_occupant(SESSION))
    assert tmux.slot_occupant(SESSION) is None
    assert refill_slot(tmux, SESSION, lst)
    assert tmux.slot_occupant(SESSION) is not None
    assert tmux.has_focus(lst)  # the user was in the list, and stays there
    assert not refill_slot(tmux, SESSION, lst)  # a filled slot is left alone
    assert len([p for p in tmux.panes(SESSION) if p.window_name == "ui"]) == 2


def test_refill_slot_does_nothing_for_a_pane_that_is_not_in_the_ui_window(tmux, tmp_path):
    started(tmux, tmp_path, "alpha")
    before = tmux.panes(SESSION)
    assert not refill_slot(tmux, SESSION, by_agent(tmux)["alpha"].pane_id)
    assert not refill_slot(tmux, SESSION, "%9999")
    assert tmux.panes(SESSION) == before


def test_refill_slot_leaves_a_list_that_up_has_not_marked_yet(tmux, tmp_path):
    started(tmux, tmp_path, "alpha")
    lst = list_pane(tmux)
    tmux.command("kill-pane", "-t", tmux.slot_occupant(SESSION))
    tmux.command("set-option", "-p", "-u", "-t", lst, "@role")  # as it is between up's new-session and its set-option
    assert not refill_slot(tmux, SESSION, lst)
    assert [p.pane_id for p in tmux.panes(SESSION) if p.window_name == "ui"] == [lst]


def test_the_placeholder_survives_ctrl_c(tmux, tmp_path):
    started(tmux, tmp_path, "alpha")
    placeholder = tmux.slot_occupant(SESSION)
    tmux.command("send-keys", "-t", placeholder, "C-c")
    time.sleep(0.3)
    assert alive(tmux, placeholder) and tmux.slot_occupant(SESSION) == placeholder


def test_up_rebuilds_the_list_around_the_running_agents_after_the_list_dies(tmux, tmp_path):
    roster = started(tmux, tmp_path, "alpha")
    alpha = by_agent(tmux)["alpha"].pane_id
    assert tmux.swap_into_slot(SESSION, alpha)
    tmux.command("kill-pane", "-t", list_pane(tmux))
    up(tmux, roster, SESSION, DUMMY, DUMMY, ui_command="sleep 600")
    assert tmux.slot_occupant(SESSION) == alpha
    assert by_agent(tmux) == {"alpha": by_agent(tmux)["alpha"]} and by_agent(tmux)["alpha"].pane_id == alpha
    assert sorted(p.role for p in tmux.panes(SESSION) if p.window_name == "ui") == ["", "list"]


def stray_placeholders(tmux):
    """Panes outside window ui that hold no agent: a placeholder parked where nothing will ever use it again."""
    return [p.pane_id for p in tmux.panes(SESSION) if p.window_name != "ui" and not p.agent]


def test_the_placeholder_is_marked_so_it_can_be_told_apart(tmux, tmp_path):
    started(tmux, tmp_path, "alpha")
    slot = tmux.slot_occupant(SESSION)
    assert next(p for p in tmux.panes(SESSION) if p.pane_id == slot).role == "placeholder"


def test_swapping_an_agent_in_closes_the_placeholder_instead_of_parking_it(tmux, tmp_path):
    started(tmux, tmp_path, "alpha", "beta")
    assert tmux.swap_into_slot(SESSION, by_agent(tmux)["alpha"].pane_id)
    assert stray_placeholders(tmux) == []
    assert tmux.slot_occupant(SESSION) == by_agent(tmux)["alpha"].pane_id


def test_removing_the_agent_on_screen_then_picking_another_leaves_no_placeholder_behind(tmux, tmp_path):
    roster = started(tmux, tmp_path, "alpha", "beta")
    assert tmux.swap_into_slot(SESSION, by_agent(tmux)["alpha"].pane_id)
    remove_session(tmux, roster, SESSION, "alpha")  # the slot gets a fresh placeholder
    assert next(p for p in tmux.panes(SESSION) if p.pane_id == tmux.slot_occupant(SESSION)).role == "placeholder"
    assert tmux.swap_into_slot(SESSION, by_agent(tmux)["beta"].pane_id)
    assert stray_placeholders(tmux) == []


def test_adopt_refuses_a_session_with_no_saved_conversation(tmux, tmp_path):
    # A fresh background session has no conversation file until its first message, so --resume would find nothing.
    roster = started(tmux, tmp_path, "alpha")
    (tmp_path / "p").mkdir()
    projects = tmp_path / "projects"
    projects.mkdir()
    with pytest.raises(ValueError, match="no saved conversation"):
        adopt_session(tmux, roster, SESSION, outside("fresh", str(tmp_path / "p"), sid="fresh-id"), DUMMY, DUMMY,
                      end=lambda pid: pytest.fail("checked before ending anything"), projects_dir=projects)
    (projects / "-p").mkdir()
    (projects / "-p" / "fresh-id.jsonl").write_text("{}\n")
    assert adopt_session(tmux, roster, SESSION, outside("fresh", str(tmp_path / "p"), sid="fresh-id"), DUMMY, DUMMY,
                         end=lambda pid: True, projects_dir=projects) == "fresh"


def test_up_on_macos_sends_tmux_copies_to_the_clipboard(tmux, tmp_path, monkeypatch):
    # Terminal.app ignores the escape sequence tmux uses to set the clipboard, so a mouse copy stayed in tmux's buffer.
    from switcher.host import macos
    started(tmux, tmp_path, "alpha")
    macos.tune_session(tmux, SESSION)
    assert tmux.command("show-options", "-sv", "copy-command").strip() == "pbcopy"


def test_up_leaves_a_copy_command_the_user_set_alone(tmux, tmp_path, monkeypatch):
    from switcher.host import macos
    # A server with no session exits at once and forgets its options, so a second session keeps this one alive.
    tmux.command("new-session", "-d", "-s", "keep", "sleep 600", ";", "set-option", "-s", "copy-command", "my-copier")
    try:
        started(tmux, tmp_path, "alpha")
        macos.tune_session(tmux, SESSION)
        assert tmux.command("show-options", "-sv", "copy-command").strip() == "my-copier"
    finally:
        tmux.command("kill-session", "-t", "keep")


def test_up_off_macos_does_not_touch_the_copy_command(tmux, tmp_path, monkeypatch):
    started(tmux, tmp_path, "alpha")
    assert tmux.command("show-options", "-sv", "copy-command").strip() == ""


def _sleep_store(tmp_path, *names):
    from switcher.sleep import SleepRecord, SleepStore
    store = SleepStore(tmp_path / "sleep", tmp_path / "bridge-sessions")
    for n in names:
        store.write(SleepRecord(n, f"sid-{n}", 1.0, str(tmp_path / n), "claude", 9), "screen")
    return store


def _sent_keys(tmux):
    sent = {}
    real = tmux.command

    def command(*args):
        if args[0] == "send-keys":
            sent[args[2]] = args[3]
        return real(*args)

    tmux.command = command
    return sent


def test_up_starts_sleepers_as_stand_ins(tmux, tmp_path):
    sent = _sent_keys(tmux)
    roster = Roster(entries(tmp_path, "a", "b"))
    store = _sleep_store(tmp_path, "a")
    up(tmux, roster, SESSION, DUMMY, DUMMY, ui_command="sleep 600", sleep=store, stand_in=lambda n: f"STANDIN {n}")
    panes = by_agent(tmux)
    assert sent[panes["a"].pane_id] == 'STANDIN a; exec "$SHELL"'
    assert sent[panes["b"].pane_id] == f'{agent_command(roster.entries[1], DUMMY, DUMMY)}; exec "$SHELL"'
    assert store.names() == {"a"}  # the record stays: the stand-in reads it


def test_up_forgets_records_not_in_roster(tmux, tmp_path):
    store = _sleep_store(tmp_path, "a", "gone")
    up(tmux, Roster(entries(tmp_path, "a")), SESSION, DUMMY, DUMMY, ui_command="sleep 600", sleep=store,
       stand_in=lambda n: f"true {n}")
    assert store.names() == {"a"}
    assert sorted(p.name for p in (tmp_path / "bridge-sessions").iterdir()) == ["sid-a.asleep"]


def test_remove_deletes_sleep_record(tmux, tmp_path):
    roster = started(tmux, tmp_path, "a", "b")
    store = _sleep_store(tmp_path, "b")
    remove_session(tmux, roster, SESSION, "b", sleep=store)
    assert store.names() == set() and list((tmp_path / "bridge-sessions").iterdir()) == []
    assert set(by_agent(tmux)) == {"a"}


# --- the same commands in PowerShell, which Windows panes speak ---

def test_every_way_to_start_an_agent_is_spelled_for_powershell_too():
    # PowerShell 5.1 has no ||. An agent line written for sh alone would leave a Windows agent at an error.
    from switcher.host.powershell import PowerShell
    from switcher.launcher import agent_command
    ps = PowerShell()
    by_id = agent_command(Entry("a", "/w", session_id="sid-1"), "claude --x", "claude", ps)
    assert by_id == "claude --x '-n' 'a' '--resume' 'sid-1'; if ($LASTEXITCODE) { claude --x '-n' 'a' '--session-id' 'sid-1' }"
    assert agent_command(Entry("a", "/w", resume_by_name=True), "claude --x", "claude", ps) == "claude --x '-n' 'a' '--resume' 'a'"
    newest = agent_command(Entry("a", "/w", permissions="normal"), "claude --x", "claude", ps)
    assert newest == "claude '-n' 'a' '--continue'; if ($LASTEXITCODE) { claude '-n' 'a' }"
    assert "||" not in by_id + newest


def test_the_list_pane_command_in_both_shells():
    import sys
    from switcher.host.powershell import PowerShell
    from switcher.host.sh import Sh
    from switcher.launcher import ui_command
    assert ui_command("sw", None, Sh()) == f"SESSION_NAME=sw {sys.executable} -P -m switcher ui"
    assert ui_command("sw", "my-ui --flag", Sh()) == "SESSION_NAME=sw my-ui --flag ui"
    assert ui_command("sw", None, PowerShell()) == f"$env:SESSION_NAME = 'sw'; & '{sys.executable}' '-P' '-m' 'switcher' 'ui'"
    assert ui_command("sw", "my-ui --flag", PowerShell()) == "$env:SESSION_NAME = 'sw'; my-ui --flag 'ui'"


def test_the_switchers_own_commands_never_run_code_from_the_folder_they_start_in(tmp_path):
    # `python -m` puts the current folder first on the import path, so a chord pressed in a session started inside
    # another checkout of this repo would run that checkout's code. -P leaves the current folder off the path.
    import sys
    from switcher.host.powershell import PowerShell
    from switcher.host.sh import Sh
    from switcher.launcher import own_command
    assert own_command(None, ["ctl", "demote"], Sh()) == f"{sys.executable} -P -m switcher ctl demote"
    assert "'-P' '-m' 'switcher' 'placeholder'" in PowerShell().placeholder()
    shadow = tmp_path / "switcher"
    shadow.mkdir()
    (shadow / "__init__.py").write_text("", encoding="utf-8")
    (shadow / "__main__.py").write_text("print('the wrong switcher')", encoding="utf-8")
    line = own_command(None, ["--version"], Sh())
    out = subprocess.run(line, shell=True, cwd=tmp_path, capture_output=True, text=True, encoding="utf-8").stdout
    assert out.strip() and "wrong" not in out
