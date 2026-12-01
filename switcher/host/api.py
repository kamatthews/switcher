"""The contract every system implements. Read this first: it is the whole list of what may differ between systems.

The host answers facts and performs effects; decisions stay in the feature that makes them. Stdlib only.
"""
from __future__ import annotations

import socket
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Mapping, NoReturn, Protocol, Sequence, TextIO

if TYPE_CHECKING:  # only for the annotation: tmuxctl is handed the host's values, so it must not be imported here
    from switcher.tmuxctl import Tmux


class Processes(Protocol):
    """One snapshot of the process table. It never sees a later exit, so take a fresh one for each question in time."""

    def alive(self, pid: int) -> bool:
        """Running, and not a zombie (which has exited and only waits for its parent to notice)."""
        ...

    def parent(self, pid: int) -> int | None: ...

    def children(self, pid: int) -> list[int]: ...

    def command(self, pid: int) -> str:
        """The command line, or "" when it cannot be read."""
        ...


class Shell(Protocol):
    """Builds one-line commands in the language the panes' shell speaks. No pane command is written any other way."""

    def quote(self, text: str) -> str: ...

    def run(self, argv: Sequence[str]) -> str:
        """A program and its arguments, each quoted."""
        ...

    def with_args(self, line: str, args: Sequence[str]) -> str:
        """The user's own command text, left as written, with quoted arguments after it."""
        ...

    def or_else(self, first: str, second: str) -> str:
        """Run `second` only if `first` failed."""
        ...

    def with_env(self, env: Mapping[str, str], line: str) -> str: ...

    def in_dir(self, folder: str, line: str) -> str:
        """Run `line` in `folder`, and not at all if the folder cannot be entered."""
        ...

    def then_prompt(self, line: str) -> str:
        """Leave a shell prompt in the pane when `line` exits, so the pane does not close with it."""
        ...

    def placeholder(self) -> str:
        """The pane that says "Pick a session on the left." and ignores ctrl-c."""
        ...

    def argv(self, line: str) -> list[str]:
        """The program and arguments that run `line`, for the places that start a process rather than type a line."""
        ...


@dataclass(frozen=True)
class Host:
    # No `name` field on purpose: `if host.name == "windows"` would be a platform check outside this package.
    processes: Callable[[], Processes]
    shell: Shell
    notify: Callable[[str, str], None]  # a desktop notification (title, body); never raises
    attach: Callable[[Sequence[str], str], NoReturn]  # hand the terminal to the multiplexer (its argv, the tab title)
    wake_bind: Callable[[Path], socket.socket]  # the list's end of the wake channel, bound and non-blocking
    wake_send: Callable[[Path, bytes], bool]  # a chord's end; False when no list is there to hear it
    mux_socket: str | None  # the multiplexer server used when SWITCHER_SOCKET is unset; None is its default server
    mux_env: Mapping[str, str] | None  # extra environment for every multiplexer call
    tune_session: Callable[["Tmux", str], None]  # options this system needs at `switcher up`
    chord_groups: frozenset[str]  # which groups in chords.py to bind: "direct", "prefix", "shift"
    key_advice: Callable[[TextIO], None]  # what setup prints when Ghostty is not installed
    missing: Mapping[str, str]  # feature -> one line on why it is not available here
