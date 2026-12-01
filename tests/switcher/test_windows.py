"""The switcher on Windows: real psmux on a private server, PowerShell panes, a dummy agent and a throwaway state."""
import json
import os
import shutil
import subprocess
import time
import uuid

import pytest

from switcher.__main__ import main
from switcher.tmuxctl import Tmux

pytestmark = pytest.mark.skipif(os.name != "nt" or shutil.which("tmux") is None, reason="needs Windows and psmux")


@pytest.fixture
def env(tmp_path):
    sock = f"sw-win-{os.getpid()}-{uuid.uuid4().hex[:6]}"
    for n in ("alpha", "terminal-agents", "beta"):
        (tmp_path / n).mkdir()
    roster = tmp_path / "roster.json"
    roster.write_text(json.dumps({"agents": [
        {"name": "alpha", "dir": str(tmp_path / "alpha")},
        {"name": "terminal-agents", "dir": str(tmp_path / "terminal-agents"), "permissions": "normal"},
    ]}), encoding="utf-8")
    (tmp_path / "state" / "sessions").mkdir(parents=True)  # never the real ~/.claude/sessions, where live agents are
    e = {**os.environ, "AGENT_CMD": "cmd /c echo agent-ran", "NO_ATTACH": "1", "SESSION_NAME": "s",
         "SWITCHER_ROSTER": str(roster), "SWITCHER_SOCKET": sock, "SWITCHER_STATE_DIR": str(tmp_path / "state"),
         "SWITCHER_UI_CMD": "Start-Sleep -Seconds 600; Write-Output"}
    e.pop("TMUX_PANE", None)
    e.pop("TMUX", None)
    yield e
    subprocess.run(["tmux", "-L", sock, "kill-server"], capture_output=True)  # a private server: nothing else is on it


def run(argv, env, capsys):
    code = main(argv, env)
    out = capsys.readouterr()
    return code, out.out, out.err


def wait_for(check, timeout=20.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(0.3)
    return False


def test_up_starts_powershell_panes_binds_the_chords_and_down_ends_it(env, tmp_path, capsys):
    code, out, _ = run(["up"], env, capsys)
    assert code == 0 and "s started with 2 agents" in out
    tmux = Tmux(socket=env["SWITCHER_SOCKET"])
    panes = {p.agent or p.role or "slot": p for p in tmux.panes("s")}
    assert set(panes) == {"list", "slot", "alpha", "terminal-agents"}
    # The slot runs the switcher's own placeholder (no sh on Windows), and each agent's line runs in its folder.
    assert wait_for(lambda: "Pick a session on the left." in tmux.capture(panes["slot"].pane_id))
    assert wait_for(lambda: "agent-ran -n alpha --continue" in tmux.capture(panes["alpha"].pane_id))
    assert str(tmp_path / "alpha") in tmux.command("display-message", "-p", "-t", panes["alpha"].pane_id,
                                                   "#{pane_current_path}")
    # psmux applies a command after answering it, so what it did shows up a moment later.
    assert wait_for(lambda: all(k in tmux.command("list-keys", "-T", "root")
                                for k in ("C-M-S-Left", "'ctl' 'prev-active'", "'ctl' 'focus-list'", "'ctl' 'demote'")))
    # Arrow keys reach PSReadLine without psmux's 500 ms escape wait, and a drag copies in panes that track the mouse.
    assert wait_for(lambda: "escape-time 10" in tmux.command("show-options", "-s"))
    assert wait_for(lambda: "mouse-selection-force on" in tmux.command("show-options", "-t", "s"))

    code, out, _ = run(["status"], env, capsys)
    assert code == 0 and "alpha" in out and "hidden" in out and "list" in out

    code, out, _ = run(["down"], env, capsys)
    assert code == 0
    code, out, _ = run(["status"], env, capsys)
    assert out.strip() == "not running"


def test_a_chord_command_swaps_the_agent_into_the_slot(env, capsys):
    assert run(["up"], env, capsys)[0] == 0
    tmux = Tmux(socket=env["SWITCHER_SOCKET"])
    alpha = next(p for p in tmux.panes("s") if p.agent == "alpha")
    # What Claude writes about itself, pointing at alpha's pane. This test's own pid is alive, which is all it needs.
    with open(os.path.join(env["SWITCHER_STATE_DIR"], "sessions", "1.json"), "w", encoding="utf-8") as f:
        json.dump({"pid": os.getpid(), "sessionId": "sid-alpha", "name": "alpha", "cwd": "C:\\w\\alpha",
                   "tmux": f"s:{alpha.window_id}.{alpha.pane_id}", "status": "idle"}, f)
    code, _, err = run(["ctl", "select", "alpha"], env, capsys)
    assert code == 0, err
    assert tmux.slot_occupant("s") == alpha.pane_id
    code, out, _ = run(["status"], env, capsys)
    assert any(line.startswith("alpha") and "on screen" in line for line in out.splitlines())


def test_add_restart_and_remove(env, tmp_path, capsys):
    assert run(["up"], env, capsys)[0] == 0
    tmux = Tmux(socket=env["SWITCHER_SOCKET"])
    list_pane = next(p.pane_id for p in tmux.panes("s") if p.role == "list")
    assert run(["add", "beta", str(tmp_path / "beta")], env, capsys)[0] == 0
    assert "beta" in {p.agent for p in tmux.panes("s")}
    assert run(["restart"], env, capsys)[0] == 0
    assert next(p.pane_id for p in tmux.panes("s") if p.role == "list") == list_pane
    assert run(["remove", "beta"], env, capsys)[0] == 0
    assert wait_for(lambda: "beta" not in {p.agent for p in tmux.panes("s")})
    names = [a["name"] for a in json.loads((tmp_path / "roster.json").read_text(encoding="utf-8"))["agents"]]
    assert names == ["alpha", "terminal-agents"]
