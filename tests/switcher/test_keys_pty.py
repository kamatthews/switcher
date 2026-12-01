import pytest

pytest.importorskip("fcntl", reason="a POSIX pty test")

import fcntl  # noqa: E402
import os
import pty
import shutil
import struct
import subprocess
import termios
import time
import uuid
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]

pytestmark = pytest.mark.skipif(shutil.which("tmux") is None, reason="needs tmux")
needs_ghostty_terminfo = pytest.mark.skipif(
    subprocess.run(["infocmp", "xterm-ghostty"], capture_output=True).returncode != 0,
    reason="needs the xterm-ghostty terminfo entry",
)

# ctrl+super+<key>, as Ghostty sends it (ctrl+alt+shift+<key>), and what the switcher should be asked to do.
CHORDS = [
    (b"\x1b[1;8D", "ctl prev-active"),
    (b"\x1b[1;8C", "ctl next-active"),
    (b"\x1b[1;8A", "ctl next-waiting"),
    (b"\x1b[1;8B", "ctl focus-list"),
    (b"\x1b[100;8u", "ctl demote"),  # ctrl+super+d: a letter is sent as its code point
]


def _bind(sock: str, stub: Path) -> None:
    """Bind every chord the way `switcher up` does, with a stub in place of this install's own switcher."""
    from switcher import chords
    from switcher.host.sh import Sh
    from switcher.tmuxctl import Tmux
    chords.bind(Tmux(socket=sock), {"direct", "prefix", "shift"}, lambda sub: Sh().run([str(stub), "ctl", sub]))


@needs_ghostty_terminfo
def test_each_chord_reaches_the_switcher_through_the_chord_table_alone(tmp_path):
    bin_dir = tmp_path / "it's a bin"  # a space and a quote: the line must survive tmux's second parse
    bin_dir.mkdir(parents=True)
    log = tmp_path / "calls.log"
    stub = bin_dir / "switcher"
    stub.write_text(f'#!/bin/sh\necho "$@" >> {log}\n')
    stub.chmod(0o755)

    sock = f"keys-{os.getpid()}-{uuid.uuid4().hex[:6]}"
    env = {**os.environ, "HOME": str(tmp_path), "TERM": "xterm-ghostty"}
    pid, fd = pty.fork()
    if pid == 0:
        # -f /dev/null: nothing but the chord table may supply the bindings or the options the chords need.
        os.execvpe("tmux", ["tmux", "-L", sock, "-f", "/dev/null", "new-session", "-s", "t", "sleep 30"], env)
    try:
        fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 120, 0, 0))
        time.sleep(1.2)
        _bind(sock, bin_dir / "switcher")
        for seq, _ in CHORDS:
            os.write(fd, seq)
            time.sleep(0.4)
        time.sleep(0.6)
        calls = log.read_text().splitlines() if log.exists() else []
    finally:
        subprocess.run(["tmux", "-L", sock, "kill-session", "-t", "t"], capture_output=True)
        try:
            os.close(fd)
            os.waitpid(pid, 0)
        except OSError:
            pass
        try:
            os.unlink(f"/tmp/tmux-{os.getuid()}/{sock}")
        except OSError:
            pass
    assert calls == [expected for _, expected in CHORDS]



# ctrl+b then an arrow: the fallback for a terminal that cannot send the chords (macOS Terminal.app has no Command modifier).
PREFIX_KEYS = [
    (b"\x02\x1b[D", "ctl prev-active"),
    (b"\x02\x1b[C", "ctl next-active"),
    (b"\x02\x1b[A", "ctl next-waiting"),
    (b"\x02\x1b[B", "ctl focus-list"),
]


def _prefix_session(tmp_path: Path, mark_switcher: bool, keys: list[bytes],
                    pane_cmd: str = "sleep 30") -> tuple[list[str], str, str]:
    """Types keys into a private tmux client on a two-pane window (plain TERM: no Ghostty).
    Returns the switcher calls, and the active pane before and after."""
    bin_dir = tmp_path / "it's a bin"  # a space and a quote: the line must survive tmux's second parse
    bin_dir.mkdir(parents=True)
    log = tmp_path / "calls.log"
    (bin_dir / "switcher").write_text(f'#!/bin/sh\necho "$@" >> {log}\n')
    (bin_dir / "switcher").chmod(0o755)

    sock = f"pfx-{os.getpid()}-{uuid.uuid4().hex[:6]}"
    env = {**os.environ, "HOME": str(tmp_path), "TERM": "xterm-256color"}
    env.pop("TMUX", None)
    tm = ["tmux", "-L", sock]
    pid, fd = pty.fork()
    if pid == 0:
        os.execvpe("tmux", [*tm, "-f", "/dev/null", "new-session", "-s", "t", "sleep 30"], env)
    active = lambda: subprocess.run([*tm, "display", "-p", "-t", "t", "#{pane_id}"], capture_output=True, text=True,
                                    env=env).stdout.strip()
    try:
        fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 120, 0, 0))
        time.sleep(1.2)
        _bind(sock, bin_dir / "switcher")
        if mark_switcher:
            subprocess.run([*tm, "set-option", "-t", "t", "@switcher", "1"], check=True, env=env)
        subprocess.run([*tm, "split-window", "-h", "-t", "t", pane_cmd], check=True, env=env)  # focus moves right
        before = active()
        for seq in keys:
            os.write(fd, seq)
            time.sleep(0.7)  # past repeat-time, so each key needs its own prefix
        time.sleep(0.5)
        calls = log.read_text().splitlines() if log.exists() else []
        after = active()
    finally:
        subprocess.run([*tm, "kill-session", "-t", "t"], capture_output=True)
        try:
            os.close(fd)
            os.waitpid(pid, 0)
        except OSError:
            pass
    return calls, before, after


def test_prefix_arrows_drive_the_switcher_inside_its_session(tmp_path):
    calls, before, after = _prefix_session(tmp_path, True, [seq for seq, _ in PREFIX_KEYS])
    assert calls == [expected for _, expected in PREFIX_KEYS]
    assert before == after  # the switcher does the moving, not select-pane


def test_prefix_arrows_still_move_between_panes_in_any_other_session(tmp_path):
    calls, before, after = _prefix_session(tmp_path, False, [b"\x02\x1b[D"])
    assert calls == []
    assert before != after  # select-pane -L went to the left pane


# ctrl+shift+<arrow> in the xterm encoding: what Terminal.app sends once its profile maps the keys (README), and what
# iTerm2, Kitty and WezTerm send out of the box.
CTRL_SHIFT_KEYS = [
    (b"\x1b[1;6D", "ctl prev-active"),
    (b"\x1b[1;6C", "ctl next-active"),
    (b"\x1b[1;6A", "ctl next-waiting"),
    (b"\x1b[1;6B", "ctl focus-list"),
]


def test_ctrl_shift_arrows_drive_the_switcher_inside_its_session(tmp_path):
    calls, _, _ = _prefix_session(tmp_path, True, [seq for seq, _ in CTRL_SHIFT_KEYS])
    assert calls == [expected for _, expected in CTRL_SHIFT_KEYS]


def test_ctrl_shift_arrows_reach_the_program_in_any_other_session(tmp_path):
    got = tmp_path / "got"
    # The pane records what it receives, so a swallowed key shows up as a missing sequence.
    calls, _, _ = _prefix_session(tmp_path, False, [b"\x1b[1;6D"],
                                  pane_cmd=f"stty raw -echo; head -c 6 > {got}; sleep 30")
    assert calls == []
    assert got.read_bytes() == b"\x1b[1;6D"
