import json
import os
import shutil
import subprocess
import sys
import uuid

import pytest

from switcher import launcher
from switcher.__main__ import main

pytestmark = pytest.mark.skipif(shutil.which("tmux") is None or os.name == "nt",
                                reason="needs tmux and a POSIX shell (test_windows.py covers psmux)")


@pytest.fixture
def env(tmp_path):
    sock = f"sw-cli-{os.getpid()}-{uuid.uuid4().hex[:6]}"
    stub = tmp_path / "fake-ui"
    stub.write_text("#!/bin/sh\nexec sleep 600\n")
    stub.chmod(0o755)
    for n in ("alpha", "terminal-agents"):
        (tmp_path / n).mkdir()
    roster = tmp_path / "roster.json"
    roster.write_text(json.dumps({"agents": [
        {"name": "alpha", "dir": str(tmp_path / "alpha")},
        {"name": "terminal-agents", "dir": str(tmp_path / "terminal-agents"), "permissions": "normal"},
    ]}))
    (tmp_path / "state" / "sessions").mkdir(parents=True)  # never the real ~/.claude/sessions, where live agents are
    e = {**os.environ, "AGENT_CMD": "true", "NO_ATTACH": "1", "SESSION_NAME": "s", "SWITCHER_ROSTER": str(roster),
         "SWITCHER_SOCKET": sock, "SWITCHER_UI_CMD": str(stub), "SWITCHER_STATE_DIR": str(tmp_path / "state")}
    e.pop("TMUX_PANE", None)
    e.pop("TMUX", None)
    yield e
    subprocess.run(["tmux", "-L", sock, "kill-session", "-t", "s"], capture_output=True)
    try:
        os.unlink(f"/tmp/tmux-{os.getuid()}/{sock}")
    except OSError:
        pass


def run(argv, env, capsys):
    code = main(argv, env)
    out = capsys.readouterr()
    return code, out.out, out.err


def test_up_then_status_lists_every_agent_and_down_ends_it(env, capsys):
    assert run(["up"], env, capsys)[0] == 0
    code, out, _ = run(["status"], env, capsys)
    assert code == 0 and "alpha" in out and "terminal-agents" in out and "list" in out
    places = [ln[32:].strip() for ln in out.splitlines()]  # fixed columns: a name may hold a space
    assert sorted(places) == ["hidden", "hidden", "list", "on screen"]  # the slot holds a placeholder after up
    assert run(["down"], env, capsys)[0] == 0
    assert run(["status"], env, capsys)[1].strip() == "not running"


def test_up_leaves_out_an_agent_that_is_already_running_and_says_so(env, capsys, tmp_path):
    # This is how the terminal agent survives a switchover: it is live in another tmux session, so it is not started twice.
    (tmp_path / "state" / "sessions" / f"{os.getpid()}.json").write_text(json.dumps({
        "pid": os.getpid(), "sessionId": "sid-t", "name": "terminal-agents", "cwd": "/elsewhere", "tmux": "acme:@3.%99",
        "status": "idle", "statusUpdatedAt": 1, "updatedAt": 1,
    }))
    code, out, err = run(["up"], env, capsys)
    assert code == 0 and "terminal-agents: already running" in err and "s started with 1 agent\n" in out
    status = run(["status"], env, capsys)[1]
    assert "alpha" in status and "terminal-agents" not in status


def _pane_pids(env):
    out = subprocess.run(["tmux", "-L", env["SWITCHER_SOCKET"], "list-panes", "-s", "-t", "=s", "-F",
                          "#{pane_id} #{@role} #{pane_pid}"], capture_output=True, text=True, check=True).stdout
    return {pane: (role, pid) for pane, role, pid in (ln.split(" ") for ln in out.splitlines())}


def test_restart_starts_only_the_list_again_and_leaves_every_agent_running(env, capsys):
    run(["up"], env, capsys)
    before = _pane_pids(env)
    code, out, _ = run(["restart"], env, capsys)
    after = _pane_pids(env)
    assert code == 0 and "list restarted" in out
    assert before.keys() == after.keys()
    for pane, (role, pid) in before.items():
        assert after[pane][0] == role  # the list keeps its role, so the chords and the next restart still find it
        assert (after[pane][1] != pid) == (role == "list")


def test_restart_without_a_switcher_running_says_so(env, capsys):
    code, _, err = run(["restart"], env, capsys)
    assert code == 1 and "not running" in err


def test_a_second_up_is_refused_with_a_message(env, capsys):
    run(["up"], env, capsys)
    code, _, err = run(["up"], env, capsys)
    assert code == 1 and "already running" in err


def test_add_and_remove_update_the_roster_file(env, capsys, tmp_path):
    run(["up"], env, capsys)
    folder = tmp_path / f"proj-{uuid.uuid4().hex[:6]}"
    folder.mkdir()
    assert run(["add", "newbie", str(folder)], env, capsys)[0] == 0
    names = [a["name"] for a in json.loads((tmp_path / "roster.json").read_text())["agents"]]
    assert names == ["alpha", "terminal-agents", "newbie"]
    assert "newbie" in run(["status"], env, capsys)[1]
    assert run(["remove", "newbie"], env, capsys)[0] == 0
    names = [a["name"] for a in json.loads((tmp_path / "roster.json").read_text())["agents"]]
    assert names == ["alpha", "terminal-agents"]


def test_removing_an_unknown_agent_fails_cleanly(env, capsys):
    run(["up"], env, capsys)
    code, _, err = run(["remove", "nobody"], env, capsys)
    assert code == 1 and "nobody" in err


def test_down_from_the_terminal_pane_needs_the_flag(env, capsys):
    run(["up"], env, capsys)
    from switcher.tmuxctl import Tmux
    terminal = next(p for p in Tmux(socket=env["SWITCHER_SOCKET"]).panes("s") if p.agent == "terminal-agents")
    env = {**env, "TMUX_PANE": terminal.pane_id}
    code, _, err = run(["down"], env, capsys)
    assert code == 1 and "terminal agent" in err
    assert run(["down", "--keep-terminal"], env, capsys)[0] == 0
    assert [p.agent for p in Tmux(socket=env["SWITCHER_SOCKET"]).panes("s")] == ["terminal-agents"]


def _fake_tmux(fail_on: str):
    from switcher.tmuxctl import Tmux, TmuxError

    def run(argv):
        if fail_on in argv:
            raise TmuxError(f"{fail_on} failed: pane gone")
        return "%5\t@1\tbeta\tbeta\t\n" if "list-panes" in argv else ""

    return Tmux(run=run)


def _roster_paths(tmp_path):
    from helpers import make_paths

    paths = make_paths(tmp_path)
    paths.roster_file.write_text(json.dumps({"agents": [{"name": "beta", "dir": str(tmp_path)}]}))
    return paths


def test_a_tmux_failure_while_removing_is_reported_and_the_roster_is_left_alone(tmp_path):
    from switcher.__main__ import ui_remove

    paths = _roster_paths(tmp_path)
    msg = ui_remove("beta", lambda label: "y", {}, _fake_tmux("kill-pane"), paths)
    assert "pane gone" in msg
    assert "beta" in paths.roster_file.read_text()


def test_a_tmux_failure_while_adding_is_reported_and_the_roster_is_left_alone(tmp_path):
    from switcher.__main__ import ui_add

    paths = _roster_paths(tmp_path)
    (tmp_path / "other").mkdir()
    answers = iter(["newbie", str(tmp_path / "other")])
    msg = ui_add(lambda label: next(answers), {}, _fake_tmux("new-window"), paths)
    assert "pane gone" in msg
    assert "newbie" not in paths.roster_file.read_text()


def test_the_cli_reports_a_tmux_failure_instead_of_a_traceback(env, capsys, monkeypatch):
    from switcher.tmuxctl import TmuxError

    def boom(*a, **k):
        raise TmuxError("no server")

    monkeypatch.setattr("switcher.launcher.up", boom)
    code, _, err = run(["up"], env, capsys)
    assert code == 1 and "no server" in err


def test_setup_seeds_an_empty_roster_and_refuses_a_missing_seed(env, capsys, tmp_path):
    env = {**env, "HOME": str(tmp_path / "home"), "SWITCHER_ROSTER": str(tmp_path / "fresh" / "roster.json"),
           "SWITCHER_GHOSTTY": "1"}
    code, _, err = run(["setup", "--seed-roster", str(tmp_path / "nope.json")], env, capsys)
    assert code == 1 and "nope.json" in err and not (tmp_path / "fresh").exists()
    code, out, _ = run(["setup"], env, capsys)
    assert code == 0 and json.loads((tmp_path / "fresh" / "roster.json").read_text()) == {"agents": []}
    assert "keybind = ctrl+super+left" in out  # printed from the package's own copy, so a wheel install has it too


def test_version_prints_the_tag_derived_version(env, capsys):
    code, out, _ = run(["--version"], env, capsys)
    assert code == 0 and out.strip() and out.strip()[0].isdigit()  # "2.0.0", or "2.0.0-3-gabc123" between tags


def test_unknown_commands_print_usage_and_exit_2(env, capsys):
    code, _, err = run(["frobnicate"], env, capsys)
    assert code == 2 and "usage" in err
    assert run(["ctl", "nonsense"], env, capsys)[0] == 2
    assert run([], env, capsys)[0] == 2


def _outside(paths, name, cwd, status="shell", kind=None, saved=True):
    sid = f"5e55{abs(hash(name)) % 10**8:08d}-0000-0000-0000-000000000000"
    (paths.sessions_dir / f"{name}.json").write_text(json.dumps({
        "pid": os.getpid(), "sessionId": sid, "name": name, "cwd": cwd, "status": status,  # our own pid: alive, never ended
        **({"kind": kind} if kind else {}),
    }))
    if saved:  # a conversation file, without which the add list leaves the session out
        conv = paths.sessions_dir.parent / "projects" / "-saved"
        conv.mkdir(parents=True, exist_ok=True)
        (conv / f"{sid}.jsonl").touch()
    return sid


def _picker(choice, group="no group"):
    """choice answers the session pick and group the group pick; a label string picks that label."""
    shown, starts = [], []

    def answer(c, labels):
        if callable(c):
            return c(labels)
        return labels.index(c) if isinstance(c, str) else c

    def pick(title, labels, initial=0):
        shown.append(labels)
        starts.append(initial)
        return answer(choice if title == "Add to switcher" else group, labels)

    pick.starts = starts
    return pick, shown


def test_add_lists_the_outside_sessions_then_a_new_agent_line_and_cancel_ends_nothing(tmp_path):
    from switcher.__main__ import ui_add

    paths = _roster_paths(tmp_path)
    (tmp_path / "lull").mkdir()
    _outside(paths, "pinewood-d9", str(tmp_path / "lull"))
    pick, shown = _picker(None)
    ended = []
    msg = ui_add(lambda label: None, {}, _fake_tmux("nothing"), paths, pick=pick, end=lambda pid: ended.append(pid) or True)
    assert msg == "cancelled" and ended == []
    assert "pinewood-d9" in shown[0][0] and "idle" in shown[0][0] and shown[0][-1].startswith("+ new agent")


def test_picking_an_idle_session_moves_it_in_without_asking(tmp_path):
    from switcher.__main__ import ui_add

    paths = _roster_paths(tmp_path)
    (tmp_path / "lull").mkdir()
    sid = _outside(paths, "pinewood-d9", str(tmp_path / "lull"))
    asked, ended = [], []
    msg = ui_add(lambda label: asked.append(label), {}, _fake_tmux("nothing"), paths, pick=_picker(0)[0],
                 end=lambda pid: ended.append(pid) or True)
    assert msg == "moved pinewood-d9 into the switcher" and asked == [] and ended == [os.getpid()]
    saved = json.loads(paths.roster_file.read_text())["agents"][-1]
    assert saved == {"name": "pinewood-d9", "dir": str(tmp_path / "lull"), "session_id": sid}


def test_a_busy_session_is_only_ended_after_a_yes(tmp_path):
    from switcher.__main__ import ui_add

    paths = _roster_paths(tmp_path)
    (tmp_path / "lull").mkdir()
    _outside(paths, "pinewood-d9", str(tmp_path / "lull"), status="busy")
    asked, ended = [], []
    msg = ui_add(lambda label: asked.append(label) or "n", {}, _fake_tmux("nothing"), paths, pick=_picker(0)[0],
                 end=lambda pid: ended.append(pid) or True)
    assert msg == "cancelled" and ended == [] and "working" in asked[0]
    msg = ui_add(lambda label: "y", {}, _fake_tmux("nothing"), paths, pick=_picker(0)[0], end=lambda pid: True)
    assert msg == "moved pinewood-d9 into the switcher"


def test_the_new_agent_line_falls_back_to_typing_a_name_and_folder(tmp_path):
    from switcher.__main__ import ui_add

    paths = _roster_paths(tmp_path)
    (tmp_path / "other").mkdir()
    answers = iter(["newbie", str(tmp_path / "other")])
    pick, _ = _picker(lambda labels: len(labels) - 1)
    msg = ui_add(lambda label: next(answers), {}, _fake_tmux("nothing"), paths, pick=pick)
    assert msg == "added newbie"


def test_the_popup_and_the_adopted_agent_use_the_rename_title_not_the_derived_name(tmp_path):
    from switcher.__main__ import ui_add

    paths = _roster_paths(tmp_path)
    (tmp_path / "lull").mkdir()
    sid = _outside(paths, "pinewood-d9", str(tmp_path / "lull"))
    rec = json.loads((paths.sessions_dir / "pinewood-d9.json").read_text())
    (paths.sessions_dir / "pinewood-d9.json").write_text(json.dumps({**rec, "nameSource": "derived"}))
    conv = paths.sessions_dir.parent / "projects" / "-x"
    conv.mkdir(parents=True)
    (conv / f"{sid}.jsonl").write_text(json.dumps({"type": "custom-title", "customTitle": "pinewood"}) + "\n")
    pick, shown = _picker(0)
    msg = ui_add(lambda label: None, {}, _fake_tmux("nothing"), paths, pick=pick, end=lambda pid: True)
    assert shown[0][0].startswith("pinewood ") and msg == "moved pinewood into the switcher"


def test_cli_is_the_console_entry_point():
    from importlib.metadata import entry_points
    (ep,) = [e for e in entry_points(group="console_scripts") if e.name == "switcher"]
    assert ep.value == "switcher.__main__:cli"


def test_chord_commands_never_import_textual():
    import subprocess, sys
    from pathlib import Path
    # PYTHONPATH is pinned to this checkout: an inherited one could point at another copy and test the wrong code.
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[2])}
    code = "import sys, switcher.__main__, switcher.ctl; print('textual' in sys.modules, switcher.__file__)"
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True, env=env).stdout.split()
    assert out[0] == "False"
    assert out[1].startswith(env["PYTHONPATH"])
    probe = "import sys, switcher.__main__; from switcher.tui import app; print('textual' in sys.modules)"
    assert subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True, check=True,
                          env=env).stdout.strip() == "True"  # the check above can tell the difference


def _grouped_paths(tmp_path, groups=(("dev-one", "DEV"), ("ops-one", "OPS"), ("dev-two", "dev"), ("loose", None))):
    from helpers import make_paths

    paths = make_paths(tmp_path)
    agents = []
    for name, group in groups:
        (tmp_path / name).mkdir()
        agents.append({"name": name, "dir": str(tmp_path / name), **({"group": group} if group else {})})
    paths.roster_file.write_text(json.dumps({"agents": agents}))
    return paths


def _grouped_tmux():
    from switcher.tmuxctl import Tmux

    return Tmux(run=lambda argv: "%5\t@1\tdev-one\tdev-one\t\n" if "list-panes" in argv else "")


def test_add_asks_for_a_group_before_ending_anything(tmp_path):
    from switcher.__main__ import ui_add

    paths = _grouped_paths(tmp_path)
    (tmp_path / "lull").mkdir()
    _outside(paths, "pinewood-d9", str(tmp_path / "lull"))
    pick, shown = _picker(0, group=None)
    ended = []
    msg = ui_add(lambda label: None, {}, _grouped_tmux(), paths, pick=pick, end=lambda pid: ended.append(pid) or True)
    assert msg == "cancelled" and ended == []
    assert shown[1] == ["DEV", "OPS", "+ new group…", "no group"]  # "dev" is the same group as "DEV"
    assert "pinewood-d9" not in paths.roster_file.read_text()


def test_add_starts_the_group_pick_on_the_last_group_used(tmp_path):
    from switcher.__main__ import ui_add
    from switcher.prefs import Prefs

    paths = _grouped_paths(tmp_path)
    Prefs(collapsed={"dev"}, last_group="ops").save(paths.prefs_file)
    (tmp_path / "lull").mkdir()
    _outside(paths, "pinewood-d9", str(tmp_path / "lull"))
    pick, _ = _picker(0, group="DEV")
    msg = ui_add(lambda label: None, {}, _grouped_tmux(), paths, pick=pick, end=lambda pid: True)
    assert msg == "moved pinewood-d9 into the switcher"
    assert pick.starts[1] == 1  # OPS, matched without regard to case
    saved = Prefs.load(paths.prefs_file)
    assert saved.last_group == "DEV" and saved.collapsed == {"dev"}
    assert json.loads(paths.roster_file.read_text())["agents"][-1]["group"] == "DEV"


def test_a_new_group_is_typed_in(tmp_path):
    from switcher.__main__ import ui_add

    paths = _grouped_paths(tmp_path)
    (tmp_path / "other").mkdir()
    answers = iter(["newbie", str(tmp_path / "other"), "Zephyr"])
    pick, _ = _picker(lambda labels: len(labels) - 1, group="+ new group…")
    msg = ui_add(lambda label: next(answers), {}, _grouped_tmux(), paths, pick=pick)
    assert msg == "added newbie"
    saved = json.loads(paths.roster_file.read_text())["agents"][-1]
    assert saved.pop("session_id")  # its own conversation, so the next start resumes exactly it
    assert saved == {"name": "newbie", "dir": str(tmp_path / "other"), "group": "Zephyr"}


def test_regroup_moves_an_agent_and_says_where(tmp_path):
    from switcher.__main__ import ui_regroup

    paths = _grouped_paths(tmp_path)
    pick, shown = _picker(None, group="OPS")
    assert ui_regroup("dev-one", pick, lambda label: None, paths) == "moved dev-one to OPS"
    assert pick.starts == [0]  # the cursor starts on the group it is in now
    groups = {a["name"]: a.get("group") for a in json.loads(paths.roster_file.read_text())["agents"]}
    assert groups["dev-one"] == "OPS"
    pick, _ = _picker(None, group="+ new group…")
    assert ui_regroup("dev-one", pick, lambda label: "ops", paths) == "moved dev-one to OPS"  # an existing spelling wins
    pick, _ = _picker(None, group=None)
    assert ui_regroup("dev-one", pick, lambda label: None, paths) == "cancelled"
    assert ui_regroup("ghost", pick, lambda label: None, paths) == "no agent named ghost"


def test_no_group_clears_it(tmp_path):
    from switcher.__main__ import ui_regroup

    paths = _grouped_paths(tmp_path)
    pick, _ = _picker(None, group="no group")
    assert ui_regroup("ops-one", pick, lambda label: None, paths) == "moved ops-one to Other"
    agent = next(a for a in json.loads(paths.roster_file.read_text())["agents"] if a["name"] == "ops-one")
    assert "group" not in agent


def test_up_ignores_a_switcher_bin_left_in_the_environment_by_the_old_switcher(env, capsys, monkeypatch):
    # The v1 switcher exported SWITCHER_BIN into the tmux server's environment, so every pane still carries it.
    env = {k: v for k, v in env.items() if k != "SWITCHER_UI_CMD"}
    env["SWITCHER_BIN"] = "/nonexistent/v1/bin/switcher"
    seen = {}

    def fake_up(*args, ui_command, **kw):
        seen["ui"] = ui_command
        return []

    monkeypatch.setattr(launcher, "up", fake_up)
    assert run(["up"], env, capsys)[0] == 0
    assert "/nonexistent" not in seen["ui"]
    assert seen["ui"].endswith(f"{sys.executable} -P -m switcher ui")


@pytest.mark.parametrize("answer", ["y", "Y", "yes", "YES", " y "])
def test_remove_takes_any_spelling_of_yes(tmp_path, answer):
    from switcher.__main__ import ui_remove

    paths = _roster_paths(tmp_path)
    msg = ui_remove("beta", lambda label: answer, {}, _fake_tmux("nothing"), paths)
    assert msg == "removed beta"


@pytest.mark.parametrize("answer", ["", "n", "no", None, "yellow"])
def test_remove_is_cancelled_by_anything_but_yes(tmp_path, answer):
    from switcher.__main__ import ui_remove

    paths = _roster_paths(tmp_path)
    assert ui_remove("beta", lambda label: answer, {}, _fake_tmux("nothing"), paths) == "cancelled"
    assert "beta" in paths.roster_file.read_text()


def test_a_busy_session_is_ended_after_a_capital_yes_too(tmp_path):
    from switcher.__main__ import ui_add

    paths = _roster_paths(tmp_path)
    (tmp_path / "lull").mkdir()
    _outside(paths, "pinewood-d9", str(tmp_path / "lull"), status="busy")
    msg = ui_add(lambda label: "Yes", {}, _fake_tmux("nothing"), paths, pick=_picker(0)[0], end=lambda pid: True)
    assert msg == "moved pinewood-d9 into the switcher"


def test_the_add_list_marks_background_sessions(tmp_path):
    from switcher.__main__ import ui_add

    paths = _roster_paths(tmp_path)
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    _outside(paths, "in-a-terminal", str(tmp_path / "a"))
    _outside(paths, "in-the-background", str(tmp_path / "b"), kind="bg")
    pick, shown = _picker(None)
    ui_add(lambda label: None, {}, _fake_tmux("nothing"), paths, pick=pick, end=lambda pid: True)
    labels = {label.split()[0]: label for label in shown[0] if not label.startswith("+")}
    assert "background" in labels["in-the-background"]
    assert "background" not in labels["in-a-terminal"]


def test_the_add_list_leaves_out_a_session_with_no_saved_conversation(tmp_path):
    from switcher.__main__ import ui_add

    paths = _roster_paths(tmp_path)
    (tmp_path / "a").mkdir()
    _outside(paths, "has-one", str(tmp_path / "a"))
    _outside(paths, "brand-new", str(tmp_path / "a"), saved=False)
    pick, shown = _picker(None)
    ui_add(lambda label: None, {}, _fake_tmux("nothing"), paths, pick=pick, end=lambda pid: True)
    names = [label.split()[0] for label in shown[0] if not label.startswith("+")]
    assert names == ["has-one"]
