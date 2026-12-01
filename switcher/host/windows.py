"""Windows, where the multiplexer is psmux: a native tmux clone that takes the same commands and installs as `tmux`.

Every Win32 call sits inside a function, so this file imports on any system and the tests can build its Host on Linux.
"""
from __future__ import annotations

import os
import socket
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING, NoReturn, Sequence, TextIO

from switcher.host.api import Host
from switcher.host.powershell import POWERSHELL, PowerShell

if TYPE_CHECKING:
    from switcher.tmuxctl import Tmux

# psmux shares one server between every session on a socket, and a server another psmux user started may run bash.
# The switcher's own server is started by the switcher, so its shell is always PowerShell.
SOCKET = "switcher"

_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_STILL_ACTIVE = 259


class WinProcesses:
    """Only `alive` is answered. The rest is used by sleep alone, which this system declares missing."""

    def alive(self, pid: int) -> bool:
        import ctypes
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return False  # no such process, or one we may not look at, which cannot be ours
        try:
            code = ctypes.c_ulong()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == _STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)

    def parent(self, pid: int) -> int | None:
        raise NotImplementedError("the process tree is not read on Windows; see `missing` in this file")

    def children(self, pid: int) -> list[int]:
        raise NotImplementedError("the process tree is not read on Windows; see `missing` in this file")

    def command(self, pid: int) -> str:
        raise NotImplementedError("command lines are not read on Windows; see `missing` in this file")


_TOAST = """
$ErrorActionPreference = 'Stop'
[void][Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime]
[void][Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime]
$template = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02)
$text = $template.GetElementsByTagName('text')
[void]$text.Item(0).AppendChild($template.CreateTextNode($env:SWITCHER_TOAST_TITLE))
[void]$text.Item(1).AppendChild($template.CreateTextNode($env:SWITCHER_TOAST_BODY))
$app = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\WindowsPowerShell\\v1.0\\powershell.exe'
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($app).Show([Windows.UI.Notifications.ToastNotification]::new($template))
"""


def notify(title: str, body: str) -> None:
    # The texts travel in the environment, so nothing in a title or hint is ever read as PowerShell. A failing toast
    # must never take the list down: a lost notification is better than a dead UI.
    env = {**os.environ, "SWITCHER_TOAST_TITLE": title, "SWITCHER_TOAST_BODY": body}
    try:
        subprocess.run([POWERSHELL, "-NoProfile", "-NonInteractive", "-Command", _TOAST], env=env, check=False,
                       capture_output=True, timeout=15, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        pass


def attach(argv: Sequence[str], title: str) -> NoReturn:
    import ctypes
    # psmux leaves the outer title alone, so the tab says "switcher" and not the shell it was opened from.
    ctypes.windll.kernel32.SetConsoleTitleW(title)  # type: ignore[attr-defined]
    # Windows has no exec: execvp starts a child and exits, and the shell then reads the keyboard alongside it.
    sys.exit(subprocess.run(list(argv)).returncode)


def wake_bind(path: Path) -> socket.socket:
    """Windows has no Unix datagram sockets, so the list listens on a localhost port and writes its number at `path`."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.setblocking(False)
        sock.bind(("127.0.0.1", 0))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(str(sock.getsockname()[1]), encoding="utf-8")
    except OSError:
        sock.close()
        raise
    return sock


def wake_send(path: Path, data: bytes) -> bool:
    # UDP cannot tell whether anyone took the message. The list deletes the port file when it closes, so a missing
    # file is the one sure sign that nobody listens; a list that crashed leaves it behind.
    try:
        port = int(path.read_text(encoding="utf-8"))
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.sendto(data, ("127.0.0.1", port))
    except (OSError, ValueError):
        return False
    return True


def tune_session(tmux: "Tmux", session: str) -> None:
    # The server is the switcher's own. psmux waits escape-time after every ESC, and with its 500 the arrow keys lag
    # or get lost, which breaks PSReadLine's history on Up.
    tmux.command("set-option", "-s", "escape-time", "10")
    # Claude and the list track the mouse, which turns psmux's drag-to-copy off; forced, a drag still copies to the
    # Windows clipboard on release and plain clicks go through to the program.
    tmux.command("set-option", "-t", session, "mouse-selection-force", "on")


def key_advice(out: TextIO) -> None:
    # Windows owns ctrl+win+arrows, so the chords are ctrl+alt+shift+arrows typed as they are: no terminal config.
    print("\nChords: ctrl+alt+shift+arrows, and ctrl+alt+shift+d to demote (Windows keeps ctrl+win+arrows for "
          "virtual desktops).", file=out)


def host() -> Host:
    return Host(
        processes=WinProcesses,
        shell=PowerShell(),
        notify=notify,
        attach=attach,
        wake_bind=wake_bind,
        wake_send=wake_send,
        mux_socket=SOCKET,
        # psmux takes its panes' shell from SHELL when a call starts its server; later calls leave it as it is.
        mux_env={"SHELL": POWERSHELL},
        tune_session=tune_session,
        # The prefix and ctrl+shift groups need tmux's `if-shell -F` on a user option, which nobody has tried on psmux.
        chord_groups=frozenset({"direct"}),
        key_advice=key_advice,
        missing={"sleep": "agents never sleep on Windows: the stand-in needs a POSIX terminal, and the process tree "
                          "is not read here"},
    )
