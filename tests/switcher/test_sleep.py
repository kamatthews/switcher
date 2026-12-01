import json
import shlex

from switcher.sleep import WAKE_PROMPT, SleepRecord, SleepStore, marker_path, resume_command


def _store(tmp_path):
    return SleepStore(tmp_path / "sleep", tmp_path / "bridge-sessions")


def _rec(name="a", since=1794405720.0):
    return SleepRecord(name=name, session_id=f"sid-{name}", since=since, dir=f"/w/{name}",
                       cmd="claude --dangerously-skip-permissions", pid=42)


def test_write_then_read_round_trips(tmp_path):
    store = _store(tmp_path)
    store.write(_rec(), "\x1b[31mhello\x1b[0m\n")
    assert store.read("a") == _rec()
    assert store.screen("a") == "\x1b[31mhello\x1b[0m\n"
    assert store.names() == {"a"}


def test_write_puts_marker_with_iso_since_and_the_folder(tmp_path):
    store = _store(tmp_path)
    store.write(_rec(), "")
    marker = json.loads(marker_path(tmp_path / "bridge-sessions", "sid-a").read_text())
    assert marker == {"name": "a", "pid": 42, "since": "2026-11-11T14:02:00Z", "waker": "switcher",
                      "dir": "/w/a"}


def test_claim_succeeds_once(tmp_path):
    store = _store(tmp_path)
    store.write(_rec(), "")
    assert store.claim("a") == _rec()
    assert store.claim("a") is None
    assert store.names() == set()


def test_forget_removes_everything(tmp_path):
    store = _store(tmp_path)
    store.write(_rec(), "screen")
    store.claim("a")
    store.write(_rec("b"), "screen")
    store.forget("a")
    store.forget("b")
    store.forget("never")
    assert list((tmp_path / "sleep").iterdir()) == []
    assert list((tmp_path / "bridge-sessions").iterdir()) == []


def test_read_corrupt_returns_none(tmp_path):
    store = _store(tmp_path)
    (tmp_path / "sleep").mkdir()
    (tmp_path / "sleep" / "a.json").write_text("{not json")
    (tmp_path / "sleep" / "b.json").write_text('{"name": "b"}')
    assert store.read("a") is None
    assert store.read("b") is None
    assert store.read("missing") is None


def test_resume_command_shape():
    assert resume_command(_rec(), None) == ('cd /w/a && { claude --dangerously-skip-permissions -n a --resume sid-a || '
                                            'claude --dangerously-skip-permissions -n a --session-id sid-a; }; exec "$SHELL"')
    assert shlex.split(resume_command(_rec(), "do it"))[-5:] == ["sid-a", "do it;", "};", "exec", "$SHELL"]


# --- who sleeps ---------------------------------------------------------------------------------------------------

from switcher.awake import AwakeFlags  # noqa: E402
from switcher.review import ReviewMarks  # noqa: E402
from switcher.sessions import Session  # noqa: E402
from switcher.host.linux import ProcProcesses  # noqa: E402
from switcher.sleep import blocking_children, sleep_candidates  # noqa: E402

T = 1_800_000_000.0


def _sess(name, status="shell", age=7200.0, pane=None, pid=7):
    return Session(session_id=f"sid-{name}", name=name, pid=pid, cwd=f"/w/{name}", pane_id=pane or f"%{name}",
                   status=status, status_since=T - age, updated_at=T - age, model_id=None, ctx_pct=None)


def _cands(tmp_path, sessions, slot=None, blocking=lambda pid: False, review=None, awake=None):
    review = review or ReviewMarks(tmp_path / "review.json")
    awake = awake or AwakeFlags(tmp_path / "awake.json")
    return [s.name for s in sleep_candidates(sessions, review, slot, awake, T, 3600, blocking)]


def test_candidate_after_an_hour_grey(tmp_path):
    assert _cands(tmp_path, [_sess("a", age=3601), _sess("b", age=3500)]) == ["a"]


def test_not_candidate_when_waiting_or_review_or_busy(tmp_path):
    review = ReviewMarks(tmp_path / "review.json")
    review.update({"sid-r": "working"}, None, T - 9000)
    review.update({"sid-r": "idle"}, None, T - 8000)  # finished a turn nobody has looked at
    sessions = [_sess("w", "waiting"), _sess("b", "busy"), _sess("r")]
    assert _cands(tmp_path, sessions, review=review) == []


def test_not_candidate_in_slot(tmp_path):
    assert _cands(tmp_path, [_sess("a", pane="%1"), _sess("b", pane="%2")], slot="%1") == ["b"]


def test_not_candidate_when_awake_flag(tmp_path):
    awake = AwakeFlags(tmp_path / "awake.json")
    awake.set("a", T + 60, now=T)
    assert _cands(tmp_path, [_sess("a"), _sess("b")], awake=awake) == ["b"]


def test_not_candidate_with_background_shell(tmp_path):
    assert _cands(tmp_path, [_sess("a", pid=7), _sess("b", pid=8)], blocking=lambda pid: pid == 7) == ["b"]


def test_clock_starts_at_seen_time(tmp_path):
    review = ReviewMarks(tmp_path / "review.json")
    review.update({"sid-a": "idle"}, "sid-a", T - 600)  # shown in the slot ten minutes ago
    assert review.seen_at("sid-a") == T - 600
    assert _cands(tmp_path, [_sess("a", age=7200)], review=review) == []
    assert review.seen_at("sid-b") is None


def _proc_child(proc, pid, child, cmdline):
    task = proc / str(pid) / "task" / str(pid)
    task.mkdir(parents=True, exist_ok=True)
    kids = task / "children"
    kids.write_text((kids.read_text() if kids.exists() else "") + f"{child} ")
    (proc / str(child)).mkdir(parents=True, exist_ok=True)
    (proc / str(child) / "cmdline").write_bytes(cmdline.replace(" ", "\0").encode() + b"\0")


def test_blocking_children_ignores_watcher_and_mcp(tmp_path):
    proc = tmp_path / "proc"
    _proc_child(proc, 10, 11, "npm exec @playwright/mcp")
    _proc_child(proc, 10, 12, "bash -c source /x/shell-snapshots/s.sh && eval 'bash \"/p/bridge\" watch'")
    _proc_child(proc, 10, 13, "bash -c source /x/shell-snapshots/s.sh && eval 'sleep 999'")
    assert blocking_children(10, ProcProcesses(proc)) is True
    import shutil
    shutil.rmtree(proc / "13")
    (proc / "10" / "task" / "10" / "children").write_text("11 12 ")
    assert blocking_children(10, ProcProcesses(proc)) is False
    assert blocking_children(99, ProcProcesses(proc)) is False


# --- putting to sleep and waking from the list --------------------------------------------------------------------

from switcher.sleep import put_to_sleep, wake_from_list  # noqa: E402
from switcher.tmuxctl import TmuxError  # noqa: E402


class RecTmux:
    """Records every tmux command, and what the sleep store held at the moment it ran."""

    def __init__(self, store, fail_on=None):
        self.store, self.fail_on, self.log = store, fail_on, []

    def command(self, *args):
        self.log.append((args[0], args, self.store.names()))
        if args[0] == self.fail_on:
            raise TmuxError("boom")
        return "\x1b[1mlast screen\x1b[0m\n" if args[0] == "capture-pane" else ""


OWN = lambda pane, pid: True  # noqa: E731


def _live(tmp_path, status="shell"):
    sessions = tmp_path / "sessions"
    sessions.mkdir(exist_ok=True)
    (sessions / "7.json").write_text(json.dumps({"pid": 7, "sessionId": "sid-a", "status": status}))
    return sessions


def test_put_to_sleep_order(tmp_path):
    store, sessions = _store(tmp_path), _live(tmp_path)
    tmux, ended = RecTmux(store), []

    def end(pid):
        ended.append((pid, store.names()))
        return True

    assert put_to_sleep(tmux, store, _sess("a", pid=7, pane="%3"), "claude", "STANDIN a", sessions, end=end, now=T, owns=OWN)
    assert [c for c, _, _ in tmux.log] == ["capture-pane", "respawn-pane"]
    assert tmux.log[0][1] == ("capture-pane", "-p", "-e", "-t", "%3") and tmux.log[0][2] == set()
    assert ended == [(7, {"a"})]
    assert tmux.log[1][1] == ("respawn-pane", "-k", "-t", "%3", 'STANDIN a; exec "$SHELL"')
    assert store.read("a") == SleepRecord("a", "sid-a", T, "/w/a", "claude", 7, idle_since=T - 7200)
    assert store.screen("a") == "\x1b[1mlast screen\x1b[0m\n"
    assert marker_path(store.bridge_sessions_dir, "sid-a").exists()


def test_put_to_sleep_aborts_when_agent_turned_busy(tmp_path):
    store, sessions = _store(tmp_path), _live(tmp_path, status="busy")
    tmux, ended = RecTmux(store), []
    assert not put_to_sleep(tmux, store, _sess("a", pid=7), "claude", "S", sessions, end=ended.append, now=T, owns=OWN)
    assert ended == [] and store.names() == set()
    (sessions / "7.json").unlink()  # exited by itself meanwhile: nothing to put to sleep either
    assert not put_to_sleep(tmux, store, _sess("a", pid=7), "claude", "S", sessions, end=ended.append, now=T, owns=OWN)
    assert ended == []


def test_put_to_sleep_undoes_when_end_fails(tmp_path):
    store, sessions = _store(tmp_path), _live(tmp_path)
    tmux = RecTmux(store)
    assert not put_to_sleep(tmux, store, _sess("a", pid=7), "claude", "S", sessions, end=lambda pid: False, now=T, owns=OWN)
    assert store.names() == set() and list(store.bridge_sessions_dir.iterdir()) == []
    assert [c for c, _, _ in tmux.log] == ["capture-pane"]
    failing = RecTmux(store, fail_on="respawn-pane")
    assert not put_to_sleep(failing, store, _sess("a", pid=7), "claude", "S", sessions, end=lambda pid: True, now=T, owns=OWN)
    assert store.names() == set()


def test_wake_from_list_claims_once(tmp_path):
    store = _store(tmp_path)
    store.write(_rec(), "")
    tmux = RecTmux(store)
    assert wake_from_list(tmux, store, "a", "%3", WAKE_PROMPT)
    assert not wake_from_list(tmux, store, "a", "%3", WAKE_PROMPT)
    assert [c for c, _, _ in tmux.log] == ["respawn-pane"]
    assert list(store.dir.iterdir()) == [] and list(store.bridge_sessions_dir.iterdir()) == []


def test_wake_from_list_passes_bridge_inbox(tmp_path):
    store = _store(tmp_path)
    store.write(_rec(), "")
    tmux = RecTmux(store)
    wake_from_list(tmux, store, "a", "%3", WAKE_PROMPT)
    _, args, _ = tmux.log[0]
    assert args[:6] == ("respawn-pane", "-k", "-t", "%3", "sh", "-c")
    assert args[6] == resume_command(_rec(), WAKE_PROMPT)
    assert " --resume sid-a /bridge:bridge-inbox || " in args[6]
    assert args[6].endswith(' --session-id sid-a /bridge:bridge-inbox; }; exec "$SHELL"')


def test_put_to_sleep_rechecks_it_is_still_wanted(tmp_path):
    store, sessions = _store(tmp_path), _live(tmp_path)
    ended = []
    assert not put_to_sleep(RecTmux(store), store, _sess("a", pid=7), "claude", "S", sessions, end=ended.append,
                            now=T, still_wanted=lambda: False)  # the user put it in the slot while the round ran
    assert ended == [] and store.names() == set()


def test_put_to_sleep_refuses_a_pid_outside_its_pane(tmp_path):
    store, sessions = _store(tmp_path), _live(tmp_path)
    ended = []
    assert not put_to_sleep(RecTmux(store), store, _sess("a", pid=7), "claude", "S", sessions, end=ended.append,
                            now=T, owns=lambda pane, pid: False)
    assert ended == [] and store.names() == set()


def test_pid_in_pane_walks_parents(tmp_path):
    from switcher.sleep import pid_in_pane
    proc = tmp_path / "proc"
    for pid, ppid in ((50, 1), (51, 50), (52, 51), (60, 1)):
        (proc / str(pid)).mkdir(parents=True)
        (proc / str(pid) / "stat").write_text(f"{pid} (a b) S {ppid} 0 0\n")
    procs = ProcProcesses(proc)
    assert pid_in_pane(50, 52, procs) and pid_in_pane(50, 50, procs)
    assert not pid_in_pane(50, 60, procs) and not pid_in_pane(50, 99, procs)


def test_record_without_idle_since_still_reads(tmp_path):
    store = _store(tmp_path)
    (tmp_path / "sleep").mkdir()
    (tmp_path / "sleep" / "a.json").write_text(json.dumps(
        {"name": "a", "session_id": "s", "since": 1.0, "dir": "/w", "cmd": "c", "pid": 1}))
    assert store.read("a").idle_since == 0.0


def test_message_starting_with_dash_is_not_a_flag():
    words = shlex.split(resume_command(_rec(), "- fix it"))
    assert not words[words.index("sid-a") + 1].startswith("-")


def test_bridge_wake_prompt_uses_the_plugin_namespaced_command():
    # Claude answered "Unknown command: /bridge-inbox" when the short name arrived as the first CLI prompt.
    from switcher.sleep import WAKE_PROMPT
    assert WAKE_PROMPT == "/bridge:bridge-inbox"


def test_sleep_checks_read_the_macos_process_table_too():
    # The same two decisions, fed from one BSD-style ps listing: this is what lets an agent sleep on a Mac.
    from switcher.host.macos import PsProcesses
    from switcher.sleep import pid_in_pane
    listing = ("  900   412 Ss   -zsh\n"
               "  950   900 S+   claude -n a\n"
               "  952   950 S    /bin/zsh -c source /Users/u/.claude/shell-snapshots/s.sh && eval 'sleep 999'\n"
               "  960   900 S+   claude -n b\n"
               "  961   960 S    /bin/zsh -c source /Users/u/.claude/shell-snapshots/s.sh && eval 'bash \"/p/bridge\" watch'\n")
    procs = PsProcesses(run=lambda argv: listing)
    assert blocking_children(950, procs) is True and blocking_children(960, procs) is False
    assert pid_in_pane(900, 952, procs) and not pid_in_pane(950, 961, procs)


def test_the_resume_line_is_built_from_the_shells_verbs():
    from switcher.host.powershell import PowerShell
    from switcher.host.sh import Sh
    rec = SleepRecord("my agent", "sid-1", 1.0, "/w/my dir", "claude --x", 9)
    assert resume_command(rec, "- fix it", Sh()) == \
        ("cd '/w/my dir' && { claude --x -n 'my agent' --resume sid-1 ' - fix it' || "
         "claude --x -n 'my agent' --session-id sid-1 ' - fix it'; }; exec \"$SHELL\"")
    # Never run on Windows (sleep is missing there); this pins what a port would send.
    assert resume_command(rec, None, PowerShell()) == \
        ("Set-Location -LiteralPath '/w/my dir'; if ($?) { claude --x '-n' 'my agent' '--resume' 'sid-1'; "
         "if ($LASTEXITCODE) { claude --x '-n' 'my agent' '--session-id' 'sid-1' } }")


def _fake_claude(tmp_path, resume_exit):
    """A stand-in for claude that logs its folder and words, and leaves with `resume_exit` when asked to --resume."""
    fake, log = tmp_path / "claude", tmp_path / "log"
    fake.write_text(f'#!/bin/sh\necho "$PWD|$*" >> {log}\ncase " $* " in *" --resume "*) exit {resume_exit};; esac\n')
    fake.chmod(0o755)
    return fake, log


def _run_wake(rec, message):
    import subprocess
    from switcher.host.sh import Sh
    subprocess.run(["sh", "-c", resume_command(rec, message, Sh())], env={"SHELL": "/bin/true", "PATH": "/usr/bin:/bin"})


def test_waking_an_agent_that_was_never_prompted_starts_its_conversation(tmp_path):
    # Claude saves no conversation until the first prompt, so --resume fails; the pane used to drop to a bare shell.
    fake, log = _fake_claude(tmp_path, resume_exit=1)
    _run_wake(SleepRecord("a", "sid-a", 1.0, str(tmp_path), str(fake), 9), "hello there")
    assert log.read_text().splitlines() == [f"{tmp_path}|-n a --resume sid-a hello there",
                                            f"{tmp_path}|-n a --session-id sid-a hello there"]


def test_waking_an_agent_with_a_conversation_resumes_it_once(tmp_path):
    fake, log = _fake_claude(tmp_path, resume_exit=0)
    _run_wake(SleepRecord("a", "sid-a", 1.0, str(tmp_path), str(fake), 9), None)
    assert log.read_text().splitlines() == [f"{tmp_path}|-n a --resume sid-a"]


def test_a_wake_whose_folder_is_gone_starts_nothing(tmp_path):
    # Without grouping, sh reads `cd X && a || b` as `(cd X && a) || b` and would start Claude in the wrong folder.
    fake, log = _fake_claude(tmp_path, resume_exit=1)
    _run_wake(SleepRecord("a", "sid-a", 1.0, str(tmp_path / "gone"), str(fake), 9), None)
    assert not log.exists()
