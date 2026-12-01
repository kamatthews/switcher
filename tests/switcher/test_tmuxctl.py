import os
import shutil
import subprocess
import time
import uuid

import pytest

from switcher.tmuxctl import PaneInfo, Tmux

pytestmark = pytest.mark.skipif(shutil.which("tmux") is None or os.name == "nt",
                                reason="needs tmux and a POSIX shell (test_windows.py covers psmux)")


class Server:
    """A private tmux server on its own socket, with window ui (list pane + slot pane) and windows a and b."""

    def __init__(self) -> None:
        self.socket = f"sw-test-{os.getpid()}-{uuid.uuid4().hex[:6]}"
        self.tmux = Tmux(socket=self.socket)
        c = self.tmux.command
        self.list_pane = c("new-session", "-d", "-s", "s", "-n", "ui", "-x", "200", "-y", "50", "-P", "-F", "#{pane_id}", "sleep 600").strip()
        self.slot_pane = c("split-window", "-h", "-t", self.list_pane, "-P", "-F", "#{pane_id}", "sleep 600").strip()
        self.a = c("new-window", "-d", "-t", "s:", "-n", "a", "-P", "-F", "#{pane_id}", "sleep 600").strip()
        self.b = c("new-window", "-d", "-t", "s:", "-n", "b", "-P", "-F", "#{pane_id}", "echo marker-b; sleep 600").strip()
        c("set-option", "-p", "-t", self.list_pane, "@role", "list")
        c("set-option", "-p", "-t", self.a, "@agent", "agent-a")

    def pid(self, pane: str) -> str:
        return self.tmux.command("display-message", "-p", "-t", pane, "#{pane_pid}").strip()

    def window_of(self, pane: str) -> str:
        return self.tmux.command("display-message", "-p", "-t", pane, "#{window_name}").strip()

    def close(self) -> None:
        subprocess.run(["tmux", "-L", self.socket, "kill-session", "-t", "s"], capture_output=True)
        try:
            os.unlink(f"/tmp/tmux-{os.getuid()}/{self.socket}")  # tmux leaves the socket file behind
        except OSError:
            pass


@pytest.fixture
def server():
    s = Server()
    yield s
    s.close()


def test_the_socket_and_runner_are_used_for_every_call():
    seen = []
    t = Tmux(socket="x", run=lambda argv: seen.append(list(argv)) or "")
    t.panes("s")
    assert seen[0][:4] == ["tmux", "-L", "x", "list-panes"]


def test_panes_reports_ids_windows_and_pane_options(server):
    by_id = {p.pane_id: p for p in server.tmux.panes("s")}
    assert set(by_id) == {server.list_pane, server.slot_pane, server.a, server.b}
    assert by_id[server.list_pane].role == "list" and by_id[server.list_pane].window_name == "ui"
    assert by_id[server.a] == PaneInfo(server.a, by_id[server.a].window_id, "a", "agent-a", "")


def test_panes_of_a_missing_session_is_empty(server):
    assert server.tmux.panes("nope") == []


def test_slot_occupant_is_the_ui_pane_that_is_not_the_list(server):
    assert server.tmux.slot_occupant("s") == server.slot_pane
    assert server.tmux.slot_occupant("nope") is None


def test_swap_keeps_the_process_and_moves_the_pane(server):
    pid_before = server.pid(server.a)
    assert server.tmux.swap_into_slot("s", server.a) is True
    assert server.tmux.slot_occupant("s") == server.a
    assert server.pid(server.a) == pid_before
    assert server.window_of(server.a) == "ui"
    assert server.window_of(server.slot_pane) == "a"  # the old occupant took the parking window


def test_swap_into_slot_ignores_an_unknown_or_current_pane(server):
    assert server.tmux.swap_into_slot("s", "%9999") is False
    assert server.tmux.swap_into_slot("s", server.slot_pane) is False
    assert server.tmux.swap_into_slot("s", server.list_pane) is False  # the list itself is never swapped
    assert server.tmux.slot_occupant("s") == server.slot_pane


def test_capture_returns_what_the_pane_printed(server):
    for _ in range(30):
        if "marker-b" in server.tmux.capture(server.b):
            break
        time.sleep(0.1)
    assert "marker-b" in server.tmux.capture(server.b)


def test_focus_makes_the_pane_active(server):
    server.tmux.swap_into_slot("s", server.a)
    server.tmux.focus(server.list_pane)
    server.tmux.focus(server.a)
    assert server.tmux.command("display-message", "-p", "-t", server.a, "#{pane_active}").strip() == "1"


def test_message_without_a_client_does_not_raise(server):
    server.tmux.message("hello")


def test_has_focus_tracks_the_active_pane_of_its_window(server):
    server.tmux.focus(server.slot_pane)
    assert server.tmux.has_focus(server.slot_pane) and not server.tmux.has_focus(server.list_pane)
    server.tmux.focus(server.list_pane)
    assert server.tmux.has_focus(server.list_pane) and not server.tmux.has_focus(server.slot_pane)


def test_has_focus_of_a_gone_pane_is_true_so_the_list_keeps_its_own_cursor(server):
    assert server.tmux.has_focus("%99999")


def _size(server, pane):
    return server.tmux.command("display-message", "-p", "-t", pane, "#{pane_width} #{pane_height}").strip()


def test_fit_windows_gives_every_hidden_window_the_slots_size(server):
    slot = _size(server, server.slot_pane)
    assert _size(server, server.a) != slot and _size(server, server.b) != slot  # otherwise the test proves nothing
    server.tmux.fit_windows("s")
    assert _size(server, server.a) == slot and _size(server, server.b) == slot
    assert _size(server, server.slot_pane) == slot  # the visible window is left alone


def test_fit_windows_of_a_missing_session_does_not_raise(server):
    server.tmux.fit_windows("nope")


def test_a_message_stays_up_long_enough_to_read():
    # tmux's default display-time is 750 ms, too short for an error such as why an add was refused.
    seen = []
    Tmux(run=lambda argv: seen.append(argv) or "").message("why it failed")
    argv = seen[0]
    assert "display-message" in argv and argv[-1] == "why it failed"
    assert int(argv[argv.index("-d") + 1]) >= 5000
