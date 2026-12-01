"""The switcher's key chords, once. `launcher.up` binds them; nothing else holds a copy. Stdlib only.

Key bindings are server-wide in tmux, so every group but `direct` checks the session option `switcher up` sets and
does what the key did before anywhere else.
"""
from dataclasses import dataclass
from typing import AbstractSet, Callable

from switcher.tmuxctl import Tmux

SESSION_OPTION = "@switcher"  # set on the switcher's session by `switcher up`


@dataclass(frozen=True)
class Chord:
    group: str  # "direct", "prefix" or "shift"; a host lists the groups it binds
    key: str
    sub: str  # the `switcher ctl` subcommand
    elsewhere: str | None = None  # what the key does in any other session; None for a key nothing else uses
    repeat: bool = False  # press again within tmux's repeat-time without a second prefix


CHORDS = (
    # ctrl+alt+shift: what Ghostty sends for ctrl+super (tmux cannot see Super), and what Windows users type directly.
    Chord("direct", "C-M-S-Left", "prev-active"),
    Chord("direct", "C-M-S-Right", "next-active"),
    Chord("direct", "C-M-S-Up", "next-waiting"),
    Chord("direct", "C-M-S-Down", "focus-list"),
    Chord("direct", "C-M-S-d", "demote"),
    # The prefix (ctrl+b), then an arrow: for a terminal that cannot send the chords above, such as macOS Terminal.app.
    Chord("prefix", "Left", "prev-active", "select-pane -L", repeat=True),
    Chord("prefix", "Right", "next-active", "select-pane -R", repeat=True),
    Chord("prefix", "Up", "next-waiting", "select-pane -U", repeat=True),
    Chord("prefix", "Down", "focus-list", "select-pane -D"),
    # ctrl+shift+arrows, no prefix. Terminal.app sends a plain arrow until its profile maps them (README).
    Chord("shift", "C-S-Left", "prev-active", "send-keys C-S-Left"),
    Chord("shift", "C-S-Right", "next-active", "send-keys C-S-Right"),
    Chord("shift", "C-S-Up", "next-waiting", "send-keys C-S-Up"),
    Chord("shift", "C-S-Down", "focus-list", "send-keys C-S-Down"),
)


def tmux_quote(text: str) -> str:
    """One word in a tmux command string. Inside single quotes tmux reads everything as it is, so a quote in the text
    closes them, is written escaped, and opens them again."""
    return "'" + text.replace("'", "'\\''") + "'"


def binding(chord: Chord, line: str) -> list[str]:
    """The tmux arguments that bind one chord to a shell line."""
    table = [] if chord.group == "prefix" else ["-n"]
    repeat = ["-r"] if chord.repeat else []
    if chord.elsewhere is None:
        return ["bind-key", *table, *repeat, chord.key, "run-shell", "-b", line]
    # Here the line sits inside a tmux command string, which tmux parses again when the key is pressed.
    return ["bind-key", *table, *repeat, chord.key, "if-shell", "-F", f"#{{{SESSION_OPTION}}}",
            f"run-shell -b {tmux_quote(line)}", chord.elsewhere]


def bind(tmux: Tmux, groups: AbstractSet[str], line_for: Callable[[str], str]) -> None:
    """Bind every chord in `groups`. `line_for` turns a ctl subcommand into the shell line that runs it."""
    for chord in CHORDS:
        if chord.group in groups:
            tmux.command(*binding(chord, line_for(chord.sub)))
