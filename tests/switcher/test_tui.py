"""The Textual list, driven headless with its pilot. Plain sync tests: each one runs its own event loop."""
import asyncio
import dataclasses
import json

import pytest

from helpers import NOW, FakeTmux, make_paths, pane, write_session

from switcher.prefs import Prefs
from switcher.slot import read_committed
from switcher.state import Poller
from switcher.tui.app import Actions, SwitcherApp
from switcher.view import EMPTY_TEXT
from switcher.wake import poke

LIST, PLACEHOLDER = "%0", "%90"


def nothing(*_args) -> str:
    return ""


def build(tmp_path, agents, occupant=PLACEHOLDER, committed=None, actions=None, sent=None, paths=None, poller_cls=Poller,
          screens=None, **kw):
    """agents: (name, pane id, group, status, age in seconds). An age under an hour puts the agent in Active."""
    kw.setdefault("tick_s", 0.05)  # fast refreshes, so a test that waits for one is not waiting on the real 1 s interval
    paths = paths or make_paths(tmp_path)
    paths.roster_file.write_text(json.dumps({"agents": [
        {"name": n, "dir": f"/w/{n}", **({"group": g} if g else {})} for n, _, g, _, _ in agents]}))
    for pid, (name, pane_id, _, status, age) in enumerate(agents, start=100):
        write_session(paths, pid, name, pane_id, status=status, age=age)
    if committed:
        paths.committed_file.write_text(json.dumps({"pane": committed}))
    fake = FakeTmux([pane(LIST, window="ui", role="list"), pane(PLACEHOLDER, window="ui"),
                     *(pane(p, n) for n, p, _, _, _ in agents)], occupant, screens=screens)
    poller = poller_cls(paths, fake, pid_alive=lambda _pid: True, clock=lambda: NOW)
    sent = [] if sent is None else sent
    from switcher.attention import Notifier
    app = SwitcherApp(poller, fake, paths, own_pane=LIST, actions=actions or Actions(nothing, nothing, nothing),
                      notifier=Notifier(send=lambda title, body: sent.append((title, body))), clock=lambda: NOW, **kw)
    return app, fake, paths


async def until(pilot, cond, timeout=10.0):
    """Wait for `cond()` to hold, checking every 20 ms. Generous, so a loaded machine or CI runner is slow, not failing;
    the caller asserts afterwards, which reports what was actually there."""
    deadline = asyncio.get_running_loop().time() + timeout
    while not cond() and asyncio.get_running_loop().time() < deadline:
        await pilot.pause(0.02)


async def refreshed(pilot, app):
    """Wait for a refresh that started after this call: the one in flight may have read the files before a change."""
    target = app.refreshes + 2
    await until(pilot, lambda: app.refreshes >= target)


def run(app, steps, size=(60, 24)):
    """Run the app headless, hand the pilot to `steps` once the first refresh is drawn, and return what it returns."""
    async def go():
        async with app.run_test(size=size) as pilot:
            await until(pilot, lambda: app.refreshes >= 1)
            await pilot.pause()
            return await steps(pilot)

    return asyncio.run(go())


def lines_of(app):
    return [ln.strip() for ln in app.list_lines()]


IDLE = 7200.0  # two hours: in the Roster, not Active


def test_the_list_shows_active_and_group_headers(tmp_path):
    app, _, _ = build(tmp_path, [("a", "%1", None, "shell", 60.0), ("b", "%2", "DEV", "shell", IDLE),
                                 ("c", "%3", "OPS", "shell", IDLE)])

    async def steps(pilot):
        return app.list_lines(), app.footer_text()

    lines, footer = run(app, steps)
    shown = [ln.strip() for ln in lines]
    assert "ACTIVE (1)" in shown and "▾ DEV (1)" in shown and "▾ OPS (1)" in shown
    assert [ln.split()[1] for ln in lines if "●" in ln] == ["a", "b", "c"]
    assert footer == "/ filter  A add  X remove  G group  D demote  ? keys"


def test_moving_down_previews_after_the_delay_and_keeps_focus_in_the_list(tmp_path):
    # A long delay, so the "not yet" check and the quick j j both hold even when a busy machine slows each key down.
    app, fake, paths = build(tmp_path, [(n, f"%{i}", None, "shell", IDLE) for i, n in enumerate("abc", start=1)],
                             preview_delay_s=2.0)

    async def steps(pilot):
        await pilot.press("down")
        assert fake.swaps == []  # not before the cursor has rested
        await until(pilot, lambda: fake.swaps == ["%2"])
        await pilot.press("j", "j")  # quickly through b to c: one swap, not two
        await until(pilot, lambda: len(fake.swaps) >= 2)

    run(app, steps)
    assert fake.swaps == ["%2", "%3"]
    assert fake.focused == []
    assert read_committed(paths.committed_file) is None  # a preview is not a choice


def test_enter_commits_and_focuses_the_pane(tmp_path):
    app, fake, paths = build(tmp_path, [("a", "%1", None, "shell", IDLE), ("b", "%2", None, "shell", IDLE)])

    async def steps(pilot):
        await pilot.press("down", "enter")
        await until(pilot, lambda: fake.focused)

    run(app, steps)
    assert fake.swaps == ["%2"]
    assert fake.focused == ["%2"]
    assert read_committed(paths.committed_file) == "%2"


def test_esc_puts_the_committed_agent_back(tmp_path):
    app, fake, _ = build(tmp_path, [("a", "%1", None, "shell", IDLE), ("b", "%2", None, "shell", IDLE)],
                         occupant="%1", committed="%1")

    async def steps(pilot):
        await pilot.press("down")
        await until(pilot, lambda: fake.swaps)
        await pilot.press("escape")
        await until(pilot, lambda: fake.focused)
        return app.cursor_key

    cursor = run(app, steps)
    assert fake.swaps == ["%2", "%1"]
    assert fake.focused == ["%1"]
    assert cursor == "sid-a"


def test_esc_when_the_committed_pane_is_gone_does_not_crash(tmp_path):
    app, fake, _ = build(tmp_path, [("a", "%1", None, "shell", IDLE), ("b", "%2", None, "shell", IDLE)],
                         occupant="%1", committed="%7")

    async def steps(pilot):
        await pilot.press("escape")
        await pilot.press("down")
        await until(pilot, lambda: fake.swaps)
        return app.is_running

    assert run(app, steps)
    assert fake.swaps == ["%2"]  # Esc did nothing, and the list still previews afterwards
    assert fake.focused == []


def test_a_collapsed_group_is_remembered_in_prefs(tmp_path):
    app, _, paths = build(tmp_path, [("a", "%1", "DEV", "shell", IDLE), ("b", "%2", "DEV", "shell", IDLE)])

    async def steps(pilot):
        assert app.cursor_key == "group:dev"  # Active is empty, so the cursor starts on the group header
        await pilot.press("enter")
        await until(pilot, lambda: "▸ DEV (2)" in lines_of(app))
        collapsed = (Prefs.load(paths.prefs_file).collapsed, lines_of(app))
        await pilot.press("space")
        await until(pilot, lambda: not Prefs.load(paths.prefs_file).collapsed)
        return collapsed, Prefs.load(paths.prefs_file).collapsed

    (saved, lines), reopened = run(app, steps)
    assert saved == {"dev"}
    assert "▸ DEV (2)" in lines and not any("●" in ln for ln in lines)
    assert reopened == set()


def test_a_group_collapsed_last_time_starts_collapsed(tmp_path):
    paths = make_paths(tmp_path)
    Prefs(collapsed={"dev"}).save(paths.prefs_file)
    app, _, _ = build(tmp_path, [("a", "%1", "DEV", "shell", IDLE)], paths=paths)

    async def steps(pilot):
        return [ln.strip() for ln in app.list_lines()]

    assert "▸ DEV (1)" in run(app, steps)


def test_outside_the_list_the_highlight_follows_the_committed_agent(tmp_path):
    app, fake, paths = build(tmp_path, [("a", "%1", None, "shell", IDLE), ("b", "%2", None, "shell", IDLE)],
                             occupant="%2")
    fake.list_focused = False

    async def steps(pilot):
        await until(pilot, lambda: app.cursor_key == "sid-b")
        return app.cursor_key

    assert run(app, steps) == "sid-b"
    assert read_committed(paths.committed_file) == "%2"  # outside the list, what is in the slot is what you chose
    assert fake.swaps == []


def test_a_poke_refreshes_before_the_next_tick(tmp_path):
    app, fake, paths = build(tmp_path, [("a", "%1", None, "shell", IDLE)], tick_s=60)

    async def steps(pilot):
        before = "\n".join(app.list_lines())
        fake._panes.append(pane("%3", "late"))
        write_session(paths, 300, "late", "%3", age=IDLE)
        poke(paths.wake_socket)
        await until(pilot, lambda: "late" in "\n".join(app.list_lines()))
        return before, "\n".join(app.list_lines())

    before, after = run(app, steps)
    assert "late" not in before and "late" in after


def test_the_list_still_starts_when_the_wake_socket_cannot_bind(tmp_path):
    paths = dataclasses.replace(make_paths(tmp_path), wake_socket=tmp_path / ("x" * 120))  # over the 107-byte limit
    app, fake, _ = build(tmp_path, [("a", "%1", None, "shell", IDLE)], paths=paths)

    async def steps(pilot):
        return "\n".join(app.list_lines())

    assert "a" in run(app, steps).split()
    assert fake.fits and set(fake.fits) == {"sw"}  # it fitted the windows at start-up; a resize while starting may add one


def test_an_empty_roster_shows_the_empty_state(tmp_path):
    app, _, _ = build(tmp_path, [])

    async def steps(pilot):
        await pilot.press("down", "enter", "escape")  # nothing to move to, open or put back
        return " ".join(ln.strip() for ln in app.list_lines() if ln.strip())

    assert EMPTY_TEXT in run(app, steps)


def test_a_failing_refresh_is_reported_once_and_does_not_end_the_list(tmp_path):
    class Boom(Poller):
        def refresh(self, now=None):
            raise RuntimeError("odd file")

    app, fake, _ = build(tmp_path, [("a", "%1", None, "shell", IDLE)], poller_cls=Boom)

    async def steps(pilot):
        await refreshed(pilot, app)
        await refreshed(pilot, app)
        return app.is_running

    assert run(app, steps)
    assert fake.messages == ["switcher: odd file"]


def test_the_cursor_row_stays_visible_when_the_list_is_taller_than_the_pane(tmp_path):
    agents = [(f"s{i:02d}", f"%{i}", None, "shell", IDLE) for i in range(1, 41)]
    app, _, _ = build(tmp_path, agents)

    async def steps(pilot):
        for _ in range(30):
            await pilot.press("down")
        return app.list_lines(), app.cursor_key

    lines, cursor = run(app, steps)
    assert cursor == "sid-s31"
    assert any("s31" in ln for ln in lines)


def test_the_mouse_wheel_scrolls_the_list_and_a_click_down_there_opens_that_agent(tmp_path):
    from textual import events

    from switcher.tui.app import AgentList

    agents = [(f"s{i:02d}", f"%{i}", None, "shell", IDLE) for i in range(1, 41)]
    app, fake, _ = build(tmp_path, agents)

    async def steps(pilot):
        before = app.list_lines()
        lst = app.query_one(AgentList)
        for _ in range(20):  # the pilot has no wheel, so post what the terminal sends
            lst.post_message(events.MouseScrollDown(lst, 3, 3, 0, 1, 0, False, False, False))
        await refreshed(pilot, app)  # a tick redraws the same cursor; the scroll must survive it
        scrolled = app.list_lines()
        await pilot.click(AgentList, offset=(3, next(n for n, ln in enumerate(scrolled) if " s40 " in ln)))
        await until(pilot, lambda: fake.focused)
        return before, scrolled

    before, scrolled = run(app, steps)
    assert not any(" s40 " in ln for ln in before) and any(" s40 " in ln for ln in scrolled)
    assert fake.focused == ["%40"]


def test_a_resize_fits_the_hidden_windows_once_it_settles(tmp_path, monkeypatch):
    import switcher.tui.app as tui_app
    monkeypatch.setattr(tui_app, "_FIT_SETTLE_S", 2.0)  # both resizes land well inside it however slow the machine
    app, fake, _ = build(tmp_path, [("a", "%1", None, "shell", IDLE)])

    async def steps(pilot):
        await pilot.resize_terminal(70, 30)
        await pilot.resize_terminal(80, 30)
        await until(pilot, lambda: len(fake.fits) >= 2, timeout=15.0)

    run(app, steps)
    assert fake.fits == ["sw", "sw"]


def test_p_pins_a_row_into_active_and_again_unpins_it(tmp_path):
    app, _, _ = build(tmp_path, [("a", "%1", None, "shell", IDLE)])

    async def steps(pilot):
        await pilot.press("p")
        await until(pilot, lambda: "ACTIVE (1)" in lines_of(app))
        pinned = lines_of(app)
        await pilot.press("p")
        await until(pilot, lambda: "ACTIVE (0)" in lines_of(app))
        return pinned, lines_of(app)

    pinned, unpinned = run(app, steps)
    assert "ACTIVE (1)" in pinned
    assert "ACTIVE (0)" in unpinned


def test_capital_d_demotes_from_active_and_never_pins(tmp_path):
    app, _, _ = build(tmp_path, [("a", "%1", None, "shell", IDLE)])

    async def steps(pilot):
        await pilot.press("D")
        await refreshed(pilot, app)
        untouched = lines_of(app)
        await pilot.press("p")
        await until(pilot, lambda: "ACTIVE (1)" in lines_of(app))
        await pilot.press("D")
        await until(pilot, lambda: "ACTIVE (0)" in lines_of(app))
        return untouched, lines_of(app)

    untouched, demoted = run(app, steps)
    assert "ACTIVE (0)" in untouched
    assert "ACTIVE (0)" in demoted


def test_demoting_moves_the_cursor_to_the_next_active_agent_so_a_triage_can_race_down_the_list(tmp_path):
    # Ages 10, 20, 30 s: all in Active, newest first, so the list reads a, b, c.
    app, _, _ = build(tmp_path, [(n, f"%{i}", None, "shell", 10.0 * i) for i, n in enumerate("abc", start=1)])

    async def steps(pilot):
        await pilot.press("D")
        await until(pilot, lambda: "ACTIVE (2)" in lines_of(app))
        first = app.cursor_key
        await pilot.press("D")
        await until(pilot, lambda: "ACTIVE (1)" in lines_of(app))
        return first, app.cursor_key

    assert run(app, steps) == ("sid-b", "sid-c")


def test_a_down_command_moves_to_the_next_agent_over_headers_and_wraps(tmp_path):
    # a and b in Active (newest first), c idle in group g: the list reads a, b, G header, c.
    app, fake, paths = build(tmp_path, [("a", "%1", None, "shell", 10.0), ("b", "%2", None, "shell", 20.0),
                                        ("c", "%3", "g", "shell", IDLE)])

    async def steps(pilot):
        keys = []
        for n in range(3):
            poke(paths.wake_socket, "down")
            await until(pilot, lambda: len(fake.swaps) > n)
            keys.append(app.cursor_key)
        return keys, list(fake.swaps)

    keys, swaps = run(app, steps)
    assert keys == ["sid-b", "sid-c", "sid-a"]
    assert swaps == ["%2", "%3", "%1"]


def test_a_demote_request_by_name_demotes_that_agent_and_a_bare_one_acts_like_d(tmp_path):
    app, _, paths = build(tmp_path, [(n, f"%{i}", None, "shell", 10.0 * i) for i, n in enumerate("abc", start=1)])

    async def steps(pilot):
        poke(paths.wake_socket, "demote b")
        await until(pilot, lambda: "ACTIVE (2)" in lines_of(app))
        named = (lines_of(app), app.cursor_key)
        poke(paths.wake_socket, "demote")
        await until(pilot, lambda: "ACTIVE (1)" in lines_of(app))
        return named, lines_of(app), app.cursor_key

    (named_lines, named_cursor), _, bare_cursor = run(app, steps)
    assert [ln.split()[1] for ln in named_lines[1:3]] == ["a", "c"]
    assert named_cursor == "sid-a"  # a request by name leaves the cursor alone
    assert bare_cursor == "sid-c"  # a bare one took the highlighted a, then moved on as D does


def test_demoting_an_agent_ready_for_review_counts_it_as_seen(tmp_path):
    # Two agents that finished while you were elsewhere; D says you are done with them, so neither stays violet.
    paths = make_paths(tmp_path)
    paths.review_file.write_text(json.dumps({"sid-a": ["review", NOW], "sid-b": ["review", NOW]}))
    app, _, _ = build(tmp_path, [("a", "%1", None, "shell", 10.0), ("b", "%2", None, "shell", 20.0)], paths=paths)

    async def steps(pilot):
        await pilot.press("D")
        await until(pilot, lambda: "ACTIVE (1)" in lines_of(app))
        await refreshed(pilot, app)
        return json.loads(paths.review_file.read_text())

    assert "sid-a" not in run(app, steps)


def test_question_mark_shows_every_key(tmp_path):
    app, _, _ = build(tmp_path, [("a", "%1", None, "shell", IDLE)])

    async def steps(pilot):
        await pilot.press("question_mark")
        await until(pilot, lambda: hasattr(app.screen, "keys_text"))
        shown = app.screen.keys_text()
        await pilot.press("escape")
        await until(pilot, lambda: app.screen is app.screen_stack[0])
        return shown, app.screen is app.screen_stack[0]

    shown, closed = run(app, steps)
    for key in ("Enter", "Esc", "pin", "demote", "add", "remove", "group", "ctrl+super", "filter", "notifications",
                "NO_ATTACH=1 switcher up", "switcher restart"):
        assert key in shown
    assert closed


def test_on_a_short_terminal_the_keys_popup_scrolls_and_keeps_its_close_hint_on_screen(tmp_path):
    from textual.containers import VerticalScroll

    app, _, _ = build(tmp_path, [("a", "%1", None, "shell", IDLE)])

    async def steps(pilot):
        await pilot.press("question_mark")
        await until(pilot, lambda: hasattr(app.screen, "keys_text"))
        await pilot.pause()
        hint = app.screen.query_one(".popup-hint").region
        body = app.screen.query_one(VerticalScroll)
        before = body.scroll_y
        for _ in range(60):  # well past the end, so a longer key list still scrolls all the way
            await pilot.press("j")
        await pilot.pause()
        return hint, app.size.height, before, body.scroll_y, body.max_scroll_y

    hint, height, before, after, most = run(app, steps, size=(48, 16))
    assert hint.height and hint.y + hint.height <= height  # "esc close" is still visible
    assert most > 0 and before == 0 and after == most  # the list was too tall, and j scrolled to its end


def test_a_waiting_agent_shows_its_hint_and_notifies_when_it_starts_waiting(tmp_path):
    sent: list = []
    app, fake, paths = build(tmp_path, [("a", "%1", None, "shell", IDLE)], sent=sent,
                             screens={"%1": "│ Allow Bash to run ls? │\n"})

    async def steps(pilot):
        write_session(paths, 100, "a", "%1", status="waiting", age=30.0)
        await until(pilot, lambda: "↳ Allow Bash to run ls?" in lines_of(app) and sent)
        return lines_of(app)

    lines = run(app, steps)
    assert "↳ Allow Bash to run ls?" in lines
    assert sent == [("a is waiting", "Allow Bash to run ls?")]


def test_a_key_runs_the_add_action_with_a_prompt(tmp_path):
    actions = Actions(add=lambda ask, pick: f"added {ask('new session name: ')}", remove=nothing, regroup=nothing)
    app, fake, _ = build(tmp_path, [("a", "%1", None, "shell", IDLE)], actions=actions)

    async def steps(pilot):
        await pilot.press("A")
        await until(pilot, lambda: app.screen is not app.screen_stack[0])
        await pilot.press("z", "e", "d", "enter")
        await until(pilot, lambda: fake.messages)

    run(app, steps)
    assert fake.messages == ["added zed"]


def test_x_and_g_act_on_the_cursor_row_and_a_pick_starts_where_asked(tmp_path):
    actions = Actions(add=nothing, remove=lambda name, ask: f"remove {name}? {ask('sure? ')}",
                      regroup=lambda name, pick, ask: f"{name} -> {pick('Group', ['DEV', 'OPS', 'Acme'], 1)}")
    app, fake, _ = build(tmp_path, [("a", "%1", None, "shell", IDLE)], actions=actions)

    async def steps(pilot):
        await pilot.press("X")
        await until(pilot, lambda: app.screen is not app.screen_stack[0])
        await pilot.press("escape")
        await until(pilot, lambda: len(fake.messages) == 1)
        await pilot.press("G")
        await until(pilot, lambda: app.screen is not app.screen_stack[0])
        await pilot.press("down", "enter")
        await until(pilot, lambda: len(fake.messages) == 2)

    run(app, steps)
    assert fake.messages == ["remove a? None", "a -> 2"]


def test_a_click_opens_an_agent_and_a_click_on_a_group_header_toggles_it(tmp_path):
    from switcher.tui.app import AgentList

    app, fake, paths = build(tmp_path, [("a", "%1", None, "shell", IDLE), ("b", "%2", None, "shell", IDLE),
                                        ("c", "%3", "DEV", "shell", IDLE)])

    async def steps(pilot):
        lines = app.list_lines()
        await pilot.click(AgentList, offset=(3, next(n for n, ln in enumerate(lines) if " b " in ln)))
        await until(pilot, lambda: fake.focused)
        await pilot.click(AgentList, offset=(3, next(n for n, ln in enumerate(lines) if "DEV" in ln)))
        await until(pilot, lambda: Prefs.load(paths.prefs_file).collapsed)

    run(app, steps)
    assert fake.swaps == ["%2"] and fake.focused == ["%2"]
    assert Prefs.load(paths.prefs_file).collapsed == {"dev"}


def test_a_pending_preview_never_swaps_after_you_leave_the_list(tmp_path):
    app, fake, _ = build(tmp_path, [("a", "%1", None, "shell", IDLE), ("b", "%2", None, "shell", IDLE)],
                         preview_delay_s=0.3)

    async def steps(pilot):
        await pilot.press("down")
        fake.list_focused = False  # a chord or a click took you into the slot before the preview was due
        await pilot.pause(0.5)

    run(app, steps)
    assert fake.swaps == []


def test_slash_filters_and_enter_opens_the_highlighted_match(tmp_path):
    app, fake, paths = build(tmp_path, [("alpha", "%1", "DEV", "shell", IDLE), ("beta", "%2", "OPS", "shell", IDLE),
                                        ("gamma", "%3", "OPS", "shell", IDLE)])

    async def steps(pilot):
        await pilot.press("slash", "g", "a", "m")
        await until(pilot, lambda: fake.swaps)  # the preview of the one match
        filtered = lines_of(app)
        await pilot.press("enter")
        await until(pilot, lambda: fake.focused)
        return filtered

    filtered = run(app, steps)
    assert any("gamma" in ln for ln in filtered)
    assert not any("alpha" in ln or "beta" in ln for ln in filtered)
    assert "▾ DEV (1)" not in filtered  # a group with no match hides
    assert fake.swaps == ["%3"] and fake.focused == ["%3"]  # the preview, then Enter commits without a second swap
    assert read_committed(paths.committed_file) == "%3"


def test_esc_clears_the_filter(tmp_path):
    app, fake, _ = build(tmp_path, [("alpha", "%1", None, "shell", IDLE), ("beta", "%2", None, "shell", IDLE)],
                         occupant="%1", committed="%1")

    async def steps(pilot):
        await pilot.press("slash", "b", "e")
        await until(pilot, lambda: "alpha" not in "\n".join(app.list_lines()))
        filtered = "\n".join(app.list_lines())
        await pilot.press("escape")
        await until(pilot, lambda: "alpha" in "\n".join(app.list_lines()))
        await pilot.pause(0.2)  # long enough for a wrong jump back to the agent to show up
        return filtered, "\n".join(app.list_lines()), list(fake.focused)

    filtered, cleared, focused = run(app, steps)
    assert "alpha" not in filtered
    assert "alpha" in cleared and "beta" in cleared
    assert focused == []  # Esc on the filter only clears it; it does not also jump back to the agent


def test_n_toggles_notifications_and_saves_it(tmp_path):
    app, fake, paths = build(tmp_path, [("a", "%1", None, "shell", IDLE)])

    async def steps(pilot):
        await pilot.press("n")
        await until(pilot, lambda: len(fake.messages) == 1)
        off = Prefs.load(paths.prefs_file).notify
        await pilot.press("n")
        await until(pilot, lambda: len(fake.messages) == 2)
        return off, Prefs.load(paths.prefs_file).notify

    assert run(app, steps) == (False, True)
    assert fake.messages == ["notifications off", "notifications on"]


def test_a_group_saved_by_an_add_survives_a_later_prefs_save(tmp_path):
    def add(ask, pick):
        prefs = Prefs.load(paths.prefs_file)
        prefs.last_group = "DEV"
        prefs.save(paths.prefs_file)
        return "added"

    paths = make_paths(tmp_path)
    app, fake, _ = build(tmp_path, [("a", "%1", None, "shell", IDLE)], paths=paths,
                         actions=Actions(add=add, remove=nothing, regroup=nothing))

    async def steps(pilot):
        await pilot.press("A")
        await until(pilot, lambda: fake.messages == ["added"])
        await pilot.press("n")
        await until(pilot, lambda: len(fake.messages) == 2)

    run(app, steps)
    saved = Prefs.load(paths.prefs_file)
    assert saved.last_group == "DEV" and saved.notify is False


def test_the_dialogs_live_in_their_own_module():
    from switcher.tui import app, dialogs

    assert app.PickScreen is dialogs.PickScreen and app.AskScreen is dialogs.AskScreen


def _usage_files(paths, pct=17, email="k@acme.org", org="Acme"):
    import os
    paths.claude_json.write_text(json.dumps({"oauthAccount": {"emailAddress": email, "organizationName": org}}))
    f = paths.status_dir / "u.json"
    f.write_text(json.dumps({"rate_limits": {"five_hour": {"used_percentage": pct, "resets_at": NOW + 3600}}}))
    os.utime(f, (NOW - 5, NOW - 5))


def test_the_account_and_usage_sit_at_the_very_bottom_under_the_key_line(tmp_path):
    paths = make_paths(tmp_path)
    _usage_files(paths)
    app, _, _ = build(tmp_path, [("a", "%1", None, "shell", IDLE)], paths=paths)

    async def steps(pilot):
        keys, usage = app.query_one("#footer"), app.query_one("#usage")
        return app.usage_lines(), keys.region, usage.region, app.size.height

    lines, keys, usage, height = run(app, steps)
    assert lines == ["k@acme.org · Acme", "5h 17% 1h00m  7d --"]
    assert usage.y == keys.y + keys.height and usage.y + usage.height == height


def test_no_usage_data_says_so(tmp_path):
    app, _, _ = build(tmp_path, [("a", "%1", None, "shell", IDLE)])

    async def steps(pilot):
        return app.usage_lines()

    assert run(app, steps) == ["usage: no data yet"]


def test_usage_is_reread_on_its_own_slower_timer_not_every_tick(tmp_path, monkeypatch):
    import switcher.tui.app as tui_app
    reads = []
    real = tui_app.read_usage
    monkeypatch.setattr(tui_app, "read_usage", lambda *a: reads.append(1) or real(*a))
    paths = make_paths(tmp_path)
    _usage_files(paths, pct=17)
    app, _, _ = build(tmp_path, [("a", "%1", None, "shell", IDLE)], paths=paths, tick_s=0.02, usage_s=0.2)

    async def steps(pilot):
        first = app.usage_lines()
        _usage_files(paths, pct=42)
        await until(pilot, lambda: "42%" in app.usage_lines()[-1] and app.refreshes >= 20)
        return first, app.usage_lines(), app.refreshes, len(reads)

    first, later, ticks, total = run(app, steps)
    assert "17%" in first[-1] and "42%" in later[-1]
    assert total < ticks / 2  # read on every refresh it would match them one for one


def test_the_list_puts_a_placeholder_back_when_the_slot_pane_exits(tmp_path):
    # Without this the list has no slot to swap into, and every key in it does nothing until the next `up`.
    app, fake, _ = build(tmp_path, [("a", "%1", None, "shell", IDLE)], occupant=None)
    fake._panes = [p for p in fake._panes if p.pane_id != PLACEHOLDER]

    async def steps(pilot):
        await until(pilot, lambda: fake.commands)
        await pilot.press("enter")
        await until(pilot, lambda: fake.swaps)

    run(app, steps)
    assert len(fake.commands) == 1 and fake.commands[0][:2] == ["split-window", "-d"]
    assert fake.swaps == ["%1"]


def _confirm_app(tmp_path):
    actions = Actions(add=nothing, remove=lambda name, ask: f"answer {ask(f'remove {name} and end its session? (y/N): ')!r}",
                      regroup=nothing)
    return build(tmp_path, [("a", "%1", None, "shell", IDLE)], actions=actions)


@pytest.mark.parametrize("key, answer", [("y", "'y'"), ("Y", "'y'"), ("n", "None"), ("enter", "None"), ("escape", "None")])
def test_a_yes_no_prompt_answers_on_one_key_with_no_as_the_default(tmp_path, key, answer):
    app, fake, _ = _confirm_app(tmp_path)

    async def steps(pilot):
        await pilot.press("X")
        await until(pilot, lambda: app.screen is not app.screen_stack[0])
        await pilot.press(key)  # no Enter after it
        await until(pilot, lambda: fake.messages)

    run(app, steps)
    assert fake.messages == [f"answer {answer}"]


def test_a_yes_no_prompt_says_which_keys_answer_it(tmp_path):
    app, fake, _ = _confirm_app(tmp_path)

    async def steps(pilot):
        await pilot.press("X")
        await until(pilot, lambda: app.screen is not app.screen_stack[0])
        text = " ".join(str(w.render()) for w in app.screen.query(".popup-hint"))
        has_input = bool(app.screen.query("Input"))
        await pilot.press("escape")
        await until(pilot, lambda: fake.messages)
        return text, has_input

    text, has_input = run(app, steps)
    assert "y yes" in text and "n no" in text and "⏎" not in text
    assert not has_input


def test_x_and_g_act_on_the_roster_name_not_the_title_claude_shows(tmp_path):
    # An agent brought in with A keeps its conversation's /rename title ("rmw session"), which can differ from the
    # name the roster and the pane's @agent carry ("rmw-session"). The actions look agents up by the roster name.
    got = []
    actions = Actions(add=nothing, remove=lambda name, ask: got.append(("X", name)) or "x",
                      regroup=lambda name, pick, ask: got.append(("G", name)) or "g")
    app, fake, paths = build(tmp_path, [("rmw-session", "%1", None, "shell", IDLE)], actions=actions)
    rec = json.loads((paths.sessions_dir / "100.json").read_text())
    (paths.sessions_dir / "100.json").write_text(json.dumps({**rec, "name": "rmw session"}))

    async def steps(pilot):
        await until(pilot, lambda: "rmw session" in "\n".join(app.list_lines()))
        await pilot.press("X")
        await until(pilot, lambda: len(fake.messages) == 1)
        await pilot.press("G")
        await until(pilot, lambda: len(fake.messages) == 2)

    run(app, steps)
    assert got == [("X", "rmw-session"), ("G", "rmw-session")]


def test_tui_runs_pending_sleeps_off_the_ui_thread(tmp_path):
    import threading

    from switcher.sleep import SleepRecord, SleepStore

    class SleepyPoller(Poller):
        def __init__(self, *a, **kw):
            super().__init__(*a, sleeps=True, blocking=lambda pid: False, **kw)

    calls = []
    done = threading.Event()

    def sleep_work(sleeps, wakes):
        calls.append(([s.name for s in sleeps], wakes, threading.current_thread() is threading.main_thread()))
        done.set()

    paths = make_paths(tmp_path)
    SleepStore(paths.sleep_dir, paths.bridge_sessions_dir).write(SleepRecord("z", "sid-z", NOW - 60, "/w/z", "c", 5), "")
    paths.bridge_log.write_text(json.dumps({"id": "1", "ts": "2027-01-15T08:00:10Z", "from": "alice/a",
                                            "to": ["alice/z"], "intent": "ASK"}) + "\n")
    agents = [("a", "%1", None, "shell", IDLE), ("b", "%2", None, "busy", IDLE)]
    app, fake, _ = build(tmp_path, agents, paths=paths, poller_cls=SleepyPoller,
                         actions=Actions(nothing, nothing, nothing, sleep=sleep_work))
    fake._panes.append(pane("%9", "z"))

    async def steps(pilot):
        await until(pilot, done.is_set)
        return list(calls)

    got = run(app, steps)
    assert got and got[0][0] == ["a"] and got[0][2] is False
    assert any(c[1] == {"z": "%9"} for c in got)
