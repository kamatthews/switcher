"""macOS."""
from __future__ import annotations

import os
import subprocess
from typing import TYPE_CHECKING, Callable, Sequence, TextIO

from switcher.host import posix
from switcher.host.api import Host
from switcher.host.sh import Sh

if TYPE_CHECKING:
    from switcher.tmuxctl import Tmux

# One listing answers every question, and these flags are the ones BSD ps and Linux's ps both take, so the tests can
# run this code for real on Linux. command is last because it is the only column that holds spaces.
PS = ["ps", "-A", "-ww", "-o", "pid=,ppid=,stat=,command="]


def _run_ps(argv: Sequence[str]) -> str:
    return subprocess.run(list(argv), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5).stdout


class PsProcesses:
    """macOS has no /proc, so one `ps` is read when the snapshot is made and every answer comes from it."""

    def __init__(self, run: Callable[[Sequence[str]], str] = _run_ps) -> None:
        self._rows: dict[int, tuple[int, str, str]] = {}
        self._kids: dict[int, list[int]] = {}
        try:
            text = run(PS)
        except (OSError, subprocess.SubprocessError):
            text = ""
        for line in text.splitlines():
            parts = line.split(None, 3)
            if len(parts) < 3 or not (parts[0].isdigit() and parts[1].isdigit()):
                continue
            pid, ppid = int(parts[0]), int(parts[1])
            self._rows[pid] = (ppid, parts[2], parts[3] if len(parts) > 3 else "")
            self._kids.setdefault(ppid, []).append(pid)

    def alive(self, pid: int) -> bool:
        if not self._rows:
            # ps itself failed. Calling every agent dead would make `switcher up` start a second copy of each, so ask
            # the kernel whether the pid exists; signal 0 checks that without touching the process.
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return False
            except OSError:
                pass  # someone else's process, but there
            return True
        row = self._rows.get(pid)
        return row is not None and not row[1].startswith("Z")

    def parent(self, pid: int) -> int | None:
        row = self._rows.get(pid)
        return row[0] if row else None

    def children(self, pid: int) -> list[int]:
        return list(self._kids.get(pid, []))

    def command(self, pid: int) -> str:
        row = self._rows.get(pid)
        return row[2] if row else ""


# The title and body go in as arguments, never spliced into the script, so no quote in them can break out of it.
_OSASCRIPT = ["osascript", "-e", "on run argv", "-e", "display notification (item 2 of argv) with title (item 1 of argv)",
              "-e", "end run", "--"]


def notify(title: str, body: str) -> None:
    # A failing osascript must never take the list down: a lost notification is better than a dead UI.
    try:
        subprocess.run([*_OSASCRIPT, title, body], check=False, capture_output=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        pass


def tune_session(tmux: "Tmux", session: str) -> None:
    """With mouse on, a drag selects in tmux, which copies to its own buffer and asks the terminal to set the clipboard.
    Terminal.app ignores that request, so the copy never reached the clipboard; pbcopy takes it there instead.
    Server-wide like every tmux copy setting, and only when the user has not chosen a copy command of their own."""
    try:
        if not tmux.command("show-options", "-sv", "copy-command").strip():
            tmux.command("set-option", "-s", "copy-command", "pbcopy")
    except RuntimeError:  # TmuxError: copying still lands in tmux's buffer, and nothing else depends on this
        pass


# What ctrl+shift+arrow must send for tmux to tell it from a plain arrow: Terminal.app sends a plain arrow until mapped.
_TERMINAL_APP_KEYS = (("Cursor Left", r"\033[1;6D"), ("Cursor Right", r"\033[1;6C"), ("Cursor Up", r"\033[1;6A"),
                      ("Cursor Down", r"\033[1;6B"))


def key_advice(out: TextIO) -> None:
    """Nothing is edited here: a terminal's own settings are not the switcher's to change."""
    posix.prefix_key_advice(out)
    print("For ctrl+shift+arrow in Terminal.app, add four key mappings: Terminal → Settings → Profiles → your profile "
          "→ Keyboard → +, with the Control and Shift modifiers and the action Send Text:", file=out)
    for key, text in _TERMINAL_APP_KEYS:
        print(f"  {key:<13} {text}", file=out)
    print("(iTerm2, Kitty and WezTerm send ctrl+shift+arrow as it is.)", file=out)


def host() -> Host:
    return Host(
        processes=PsProcesses,
        shell=Sh(),
        notify=notify,
        attach=posix.attach,
        wake_bind=posix.wake_bind,
        wake_send=posix.wake_send,
        mux_socket=None,
        mux_env=None,
        tune_session=tune_session,
        chord_groups=posix.ALL_CHORD_GROUPS,
        key_advice=key_advice,
        missing={},
    )
