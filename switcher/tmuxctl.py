"""The only module that runs tmux. Panes are always addressed by pane id (%N), which survives being swapped."""
import os
import subprocess
from dataclasses import dataclass
from typing import Callable, Mapping, Sequence

from switcher import host

MESSAGE_MS = 6000  # how long a status message stays up
PLACEHOLDER_ROLE = "placeholder"  # the @role of the "Pick a session" pane


class TmuxError(RuntimeError):
    pass


@dataclass(frozen=True)
class PaneInfo:
    pane_id: str
    window_id: str
    window_name: str
    agent: str  # the @agent pane option, set when the launcher starts the pane
    role: str  # the @role pane option; "list" marks the list pane


def default_socket(env: Mapping[str, str]) -> str | None:
    """SWITCHER_SOCKET, else the server this system's host names, else the multiplexer's default server."""
    return env.get("SWITCHER_SOCKET") or host.current().mux_socket


def _subprocess_run(argv: Sequence[str]) -> str:
    extra = host.current().mux_env
    env = {**os.environ, **extra} if extra else None
    r = subprocess.run(list(argv), capture_output=True, text=True, encoding="utf-8", errors="replace", env=env)
    if r.returncode != 0:
        raise TmuxError(r.stderr.strip() or f"tmux exited {r.returncode}")
    return r.stdout


def occupant_in(panes: Sequence[PaneInfo]) -> str | None:
    """The pane in the right-hand slot: whichever pane in window "ui" is not the list."""
    return next((p.pane_id for p in panes if p.window_name == "ui" and p.role != "list"), None)


_PANE_FORMAT = "#{pane_id}\t#{window_id}\t#{window_name}\t#{@agent}\t#{@role}"


class Tmux:
    def __init__(self, socket: str | None = None, run: Callable[[Sequence[str]], str] | None = None) -> None:
        self._socket = socket
        self._run = run or _subprocess_run

    def command(self, *args: str) -> str:
        """Run any tmux command on this server and return its output."""
        argv = ["tmux", *(["-L", self._socket] if self._socket else []), *args]
        return self._run(argv)

    def panes(self, session: str) -> list[PaneInfo]:
        try:
            out = self.command("list-panes", "-s", "-t", f"={session}", "-F", _PANE_FORMAT)
        except TmuxError:
            return []
        panes = []
        for line in out.splitlines():
            parts = line.split("\t")
            if len(parts) == 5:
                panes.append(PaneInfo(*parts))
        return panes

    def capture(self, pane_id: str) -> str:
        try:
            return self.command("capture-pane", "-p", "-t", pane_id)
        except TmuxError:
            return ""

    def slot_occupant(self, session: str) -> str | None:
        return occupant_in(self.panes(session))

    def fit_windows(self, session: str) -> None:
        """Resize every hidden window to the slot's size, so a swap never makes an agent redraw its whole screen.

        The height is the slot's window height, not the slot pane's: tmux keeps a row back from every pane for the
        status line even when it is off, and a one-pane window loses that same row, so the pane ends up the slot's height.
        """
        slot = self.slot_occupant(session)
        if slot is None:
            return
        try:
            width, height = self.command("display-message", "-p", "-t", slot, "#{pane_width} #{window_height}").split()
        except (TmuxError, ValueError):
            return
        windows = {p.window_id for p in self.panes(session) if p.window_name != "ui"}
        for window in sorted(windows):
            try:
                # "manual" stops tmux re-fitting the window to a client or session size on its own later.
                self.command("set-option", "-w", "-t", window, "window-size", "manual")
                self.command("resize-window", "-t", window, "-x", width, "-y", height)
            except TmuxError:
                pass  # the window closed while we were working; the others still need fitting

    def swap_into_slot(self, session: str, pane_id: str) -> bool:
        panes = self.panes(session)
        occupant = occupant_in(panes)  # one list-panes for both questions: each tmux call waits for a busy CPU
        known = {p.pane_id: p for p in panes}
        if occupant is None or pane_id == occupant or pane_id not in known or known[pane_id].role == "list":
            return False
        # A placeholder swapped out would sit alone in the agent's old window for good, so it is closed in the same
        # command list, which also closes that window.
        close = [";", "kill-pane", "-t", occupant] if known.get(occupant) and known[occupant].role == PLACEHOLDER_ROLE else []
        try:
            self.command("swap-pane", "-d", "-s", pane_id, "-t", occupant, *close)
        except TmuxError:
            return False
        return True

    def focus(self, pane_id: str) -> None:
        try:
            self.command("select-pane", "-t", pane_id)
        except TmuxError:
            pass

    def has_focus(self, pane_id: str) -> bool:
        """Whether the pane is the selected one in its window. True when tmux cannot say, so a caller changes nothing."""
        try:
            return self.command("display-message", "-p", "-t", pane_id, "#{pane_active}").strip() != "0"
        except TmuxError:
            return True

    def message(self, text: str) -> None:
        try:
            # tmux's default display-time is 750 ms, too short to read an error such as why an add was refused.
            self.command("display-message", "-d", str(MESSAGE_MS), text)
        except TmuxError:
            pass  # no client is attached, so there is nobody to show it to
