"""The chord table: one copy of every binding, bound per group."""
from switcher import chords, host
from switcher.chords import CHORDS, Chord, binding, tmux_quote


class Recorder:
    def __init__(self):
        self.calls = []

    def command(self, *args):
        self.calls.append(list(args))
        return ""


def test_a_direct_chord_runs_its_line_with_no_prefix_and_no_condition():
    assert binding(Chord("direct", "C-M-S-d", "demote"), "sw ctl demote") == \
        ["bind-key", "-n", "C-M-S-d", "run-shell", "-b", "sw ctl demote"]


def test_a_prefix_chord_only_acts_in_the_switchers_session_and_repeats():
    assert binding(Chord("prefix", "Left", "prev-active", "select-pane -L", repeat=True), "sw ctl prev-active") == \
        ["bind-key", "-r", "Left", "if-shell", "-F", "#{@switcher}", "run-shell -b 'sw ctl prev-active'", "select-pane -L"]


def test_a_shift_chord_passes_the_key_on_anywhere_else():
    assert binding(Chord("shift", "C-S-Up", "next-waiting", "send-keys C-S-Up"), "sw ctl next-waiting") == \
        ["bind-key", "-n", "C-S-Up", "if-shell", "-F", "#{@switcher}", "run-shell -b 'sw ctl next-waiting'", "send-keys C-S-Up"]


def test_a_line_with_quotes_survives_being_put_inside_a_tmux_command():
    assert tmux_quote("'/my bin/sw' ctl x") == "''\\''/my bin/sw'\\'' ctl x'"


def test_every_group_has_the_four_arrows_and_only_direct_has_demote():
    by_group = {g: sorted(c.sub for c in CHORDS if c.group == g) for g in ("direct", "prefix", "shift")}
    arrows = ["focus-list", "next-active", "next-waiting", "prev-active"]
    assert by_group == {"direct": sorted([*arrows, "demote"]), "prefix": arrows, "shift": arrows}
    assert len({(c.group, c.key) for c in CHORDS}) == len(CHORDS)


def test_bind_only_binds_the_groups_asked_for():
    posix, win = Recorder(), Recorder()
    chords.bind(posix, host.build("linux").chord_groups, lambda sub: f"sw ctl {sub}")
    chords.bind(win, host.build("win32").chord_groups, lambda sub: host.build("win32").shell.run(["py", "ctl", sub]))
    assert len(posix.calls) == len(CHORDS)
    assert [c[2] for c in win.calls] == ["C-M-S-Left", "C-M-S-Right", "C-M-S-Up", "C-M-S-Down", "C-M-S-d"]
    assert win.calls[-1] == ["bind-key", "-n", "C-M-S-d", "run-shell", "-b", "& 'py' 'ctl' 'demote'"]
