import json
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path

import pytest

from switcher.__main__ import main
from switcher.tmuxctl import Tmux

REPO = Path(__file__).resolve().parents[2]

pytestmark = pytest.mark.skipif(shutil.which("tmux") is None or os.name == "nt",
                                reason="needs tmux and a POSIX shell (test_windows.py covers psmux)")

NAMES = ["alpha", "beta", "gamma"]


@pytest.fixture
def world(tmp_path, monkeypatch):
    sock = f"sw-e2e-{os.getpid()}-{uuid.uuid4().hex[:6]}"
    state = tmp_path / "state"
    (state / "sessions").mkdir(parents=True)
    (state / "status").mkdir()
    for n in NAMES:
        (tmp_path / n).mkdir()
    roster = tmp_path / "roster.json"
    roster.write_text(json.dumps({"agents": [{"name": n, "dir": str(tmp_path / n)} for n in NAMES]}))
    # The tmux server and the list pane inherit this process's environment, so it is set for real here. The list runs on
    # this interpreter because it has Textual, and PYTHONPATH keeps it on this checkout.
    for k, v in {"AGENT_CMD": "true", "NO_ATTACH": "1", "SESSION_NAME": "s", "SWITCHER_ROSTER": str(roster),
                 "SWITCHER_SOCKET": sock, "SWITCHER_UI_CMD": f"{sys.executable} -m switcher", "PYTHONPATH": str(REPO),
                 "SWITCHER_STATE_DIR": str(state)}.items():
        monkeypatch.setenv(k, v)
    for k in ("TMUX", "TMUX_PANE"):
        monkeypatch.delenv(k, raising=False)
    yield Tmux(socket=sock), state
    subprocess.run(["tmux", "-L", sock, "kill-session", "-t", "s"], capture_output=True)
    try:
        os.unlink(f"/tmp/tmux-{os.getuid()}/{sock}")
    except OSError:
        pass


def list_screen(tmux: Tmux) -> str:
    lst = next(p for p in tmux.panes("s") if p.role == "list")
    return tmux.capture(lst.pane_id)


def describe(tmux: Tmux) -> str:
    """For failure messages: the list pane's size and what it shows, line lengths included."""
    lst = next(p for p in tmux.panes("s") if p.role == "list")
    size = tmux.command("display-message", "-p", "-t", lst.pane_id, "#{pane_width}x#{pane_height}").strip()
    lines = [ln for ln in tmux.capture(lst.pane_id).splitlines() if ln.strip()]
    return f"pane {size}\n" + "\n".join(f"{len(ln):3d} {ln}" for ln in lines)


def wait_for(predicate, seconds=8.0):
    end = time.time() + seconds
    while time.time() < end:
        if predicate():
            return True
        time.sleep(0.2)
    return False


def test_the_real_list_shows_sessions_and_enter_puts_the_chosen_one_in_the_slot(world, capsys):
    tmux, state = world
    assert main(["up"], os.environ) == 0
    agents = {p.agent: p.pane_id for p in tmux.panes("s") if p.agent}
    assert set(agents) == set(NAMES)

    now_ms = int(time.time() * 1000) - 60_000  # all three went idle a minute ago, so they are all Active
    for n in NAMES:
        pid = int(tmux.command("display-message", "-p", "-t", agents[n], "#{pane_pid}").strip())
        (state / "sessions" / f"{pid}.json").write_text(json.dumps({
            "pid": pid, "sessionId": f"sid-{n}", "name": n, "cwd": f"/w/{n}", "tmux": f"s:@1.{agents[n]}",
            "status": "shell", "statusUpdatedAt": now_ms, "updatedAt": now_ms,
        }))
        (state / "status" / f"sid-{n}.json").write_text(json.dumps({
            "model": {"id": "claude-sonnet-5-5"}, "context_window": {"used_percentage": 32.0},
        }))

    # The pane is resized by the split right after the list starts, so wait for a frame drawn at the final width.
    drawn = lambda: all(t in list_screen(tmux) for t in ("ACTIVE (3)", "S-5.5", "32%", "1m"))  # noqa: E731
    assert wait_for(drawn), describe(tmux)
    screen = list_screen(tmux)

    shown = [re.search(r"●\s+(\S+)", line).group(1) for line in screen.splitlines() if "●" in line]
    lst = next(p for p in tmux.panes("s") if p.role == "list").pane_id
    tmux.command("send-keys", "-t", lst, "j")
    time.sleep(0.5)
    tmux.command("send-keys", "-t", lst, "Enter")
    assert wait_for(lambda: tmux.slot_occupant("s") == agents[shown[1]]), (shown, tmux.slot_occupant("s"))

    seen = {tmux.slot_occupant("s")}
    for _ in range(3):
        assert main(["ctl", "next-active"], os.environ) == 0
        seen.add(tmux.slot_occupant("s"))
    assert seen == set(agents.values())  # three steps visit every Active session and wrap

    assert main(["down"], os.environ) == 0
    capsys.readouterr()
    assert tmux.panes("s") == []


_DUMMY_AGENT = r'''
import json, os, signal, sys, time
name = sys.argv[sys.argv.index("-n") + 1]
state = os.environ["SWITCHER_STATE_DIR"]
with open(os.path.join(state, f"argv-{name}.txt"), "a") as f:
    f.write(" ".join(sys.argv[1:]) + "\n")
me = os.path.join(state, "sessions", f"{os.getpid()}.json")
old = int((time.time() - 7200) * 1000)
with open(me, "w") as f:
    json.dump({"pid": os.getpid(), "sessionId": f"sid-{name}", "name": name, "cwd": os.getcwd(),
               "tmux": f"s:@1.{os.environ['TMUX_PANE']}", "status": "shell", "statusUpdatedAt": old,
               "updatedAt": old}, f)


def bye(*_):
    os.unlink(me)
    sys.exit(0)


signal.signal(signal.SIGTERM, bye)
while True:
    time.sleep(1)
'''


def test_sleep_and_wake_round_trip(world, tmp_path, monkeypatch):
    from switcher.__main__ import _sleep_round
    from switcher.sleep import WAKE_PROMPT, SleepStore, marker_path
    from switcher.state import Poller, default_paths

    tmux, state = world
    dummy = tmp_path / "dummy_agent.py"
    dummy.write_text(_DUMMY_AGENT)
    monkeypatch.setenv("AGENT_CMD", f"{sys.executable} {dummy}")
    monkeypatch.setenv("SWITCHER_SLEEP_AFTER_S", "0")
    assert main(["up"], os.environ) == 0
    # The real list would put them to sleep by itself; this test drives one round by hand, so it runs no list.
    lst = next(p.pane_id for p in tmux.panes("s") if p.role == "list")
    tmux.command("respawn-pane", "-k", "-t", lst, "sleep 600")
    paths = default_paths(os.environ)
    store = SleepStore(paths.sleep_dir, paths.bridge_sessions_dir)
    assert wait_for(lambda: len(list((state / "sessions").glob("*.json"))) == len(NAMES))
    pids = {json.loads(f.read_text())["name"]: json.loads(f.read_text())["pid"] for f in (state / "sessions").glob("*.json")}

    poller = Poller(paths, tmux, sleeps=True)
    poller.refresh()
    assert sorted(s.name for s in poller.pending_sleeps) == sorted(NAMES)
    _sleep_round(poller.pending_sleeps, {}, os.environ, tmux, paths)

    alpha = next(p.pane_id for p in tmux.panes("s") if p.agent == "alpha")
    assert wait_for(lambda: "asleep since" in tmux.capture(alpha)), tmux.capture(alpha)
    assert store.names() == set(NAMES)
    assert marker_path(paths.bridge_sessions_dir, "sid-alpha").exists()
    assert not os.path.exists(f"/proc/{pids['alpha']}")
    snap = poller.refresh()
    assert {r.session.name: r.state for r in snap.roster}["alpha"] == "asleep"

    with paths.bridge_log.open("a") as f:
        f.write(json.dumps({"id": "w1", "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "thread": "t",
                            "intent": "ASK", "from": "alice/beta", "to": ["alice/alpha"], "subject": "s"}) + "\n")
    poller.refresh()
    assert poller.pending_wakes == {"alpha"}
    _sleep_round([], {"alpha": alpha}, os.environ, tmux, paths)

    argv = state / "argv-alpha.txt"
    assert wait_for(lambda: argv.exists() and "--resume sid-alpha " + WAKE_PROMPT in argv.read_text()), \
        argv.read_text() if argv.exists() else "no argv file"
    assert store.names() == {"beta", "gamma"}
    assert not marker_path(paths.bridge_sessions_dir, "sid-alpha").exists()
    assert wait_for(lambda: "alpha" in {json.loads(f.read_text())["name"] for f in (state / "sessions").glob("*.json")})


def test_the_real_list_puts_idle_agents_to_sleep_by_itself(world, tmp_path, monkeypatch):
    tmux, state = world
    dummy = tmp_path / "dummy_agent.py"
    dummy.write_text(_DUMMY_AGENT)
    monkeypatch.setenv("AGENT_CMD", f"{sys.executable} {dummy}")
    monkeypatch.setenv("SWITCHER_SLEEP_AFTER_S", "0")
    assert main(["up"], os.environ) == 0
    alpha = next(p.pane_id for p in tmux.panes("s") if p.agent == "alpha")
    assert wait_for(lambda: "asleep since" in tmux.capture(alpha), seconds=20), tmux.capture(alpha)
    assert wait_for(lambda: "☾" in list_screen(tmux), seconds=10), describe(tmux)
