"""The host layer: all three systems build on Linux, both shell dialects say what they should, and the macOS process
table is run for real against /proc."""
import dataclasses
import io
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from switcher import host
from switcher.host import linux, macos, windows
from switcher.host.powershell import POWERSHELL, PowerShell
from switcher.host.sh import Sh

PLATFORMS = ("linux", "darwin", "win32")


@pytest.mark.parametrize("platform", PLATFORMS)
def test_every_system_builds_a_whole_host_on_any_system(platform):
    h = host.build(platform)
    assert {f.name for f in dataclasses.fields(h)} == {f.name for f in dataclasses.fields(host.Host)}
    assert h.chord_groups <= {"direct", "prefix", "shift"} and "direct" in h.chord_groups
    out = io.StringIO()
    h.key_advice(out)
    assert out.getvalue().strip()


def test_an_unknown_system_is_refused_rather_than_run_as_another():
    with pytest.raises(RuntimeError, match="does not run on freebsd14"):
        host.build("freebsd14")


def test_the_current_host_is_this_system_and_is_built_once():
    assert host.current() is host.current()
    assert type(host.current().shell) is type(host.build(sys.platform).shell)


def test_only_windows_lacks_sleep_and_it_says_why():
    assert host.build("linux").missing == {} and host.build("darwin").missing == {}
    assert list(host.build("win32").missing) == ["sleep"] and host.build("win32").missing["sleep"]


def test_windows_runs_its_own_server_with_powershell_as_its_shell():
    h = host.build("win32")
    assert h.mux_socket == "switcher" and h.mux_env == {"SHELL": POWERSHELL}
    assert host.build("linux").mux_socket is None and host.build("darwin").mux_env is None


# --- the two dialects, verb by verb ---

def test_sh_verbs():
    sh = Sh()
    assert sh.quote("it's") == "'it'\"'\"'s'"
    assert sh.run(["/usr/bin/python3", "-m", "switcher", "ctl", "demote"]) == "/usr/bin/python3 -m switcher ctl demote"
    assert sh.run(["/opt/my tools/py", "a b"]) == "'/opt/my tools/py' 'a b'"
    assert sh.with_args("claude --dangerously-skip-permissions", ["-n", "my agent"]) == \
        "claude --dangerously-skip-permissions -n 'my agent'"
    assert sh.or_else("a --continue", "a") == "a --continue || a"
    assert sh.with_env({"SESSION_NAME": "switcher"}, "x ui") == "SESSION_NAME=switcher x ui"
    assert sh.in_dir("/w/my dir", "claude") == "cd '/w/my dir' && { claude; }"
    assert sh.then_prompt("claude") == 'claude; exec "$SHELL"'
    assert sh.argv("echo hi") == ["sh", "-c", "echo hi"]


def test_the_sh_placeholder_prints_its_line_and_outlives_ctrl_c():
    proc = subprocess.Popen(Sh().placeholder(), shell=True, stdout=subprocess.PIPE, text=True, encoding="utf-8")
    try:
        assert proc.stdout.readline() == "Pick a session on the left.\n"
        proc.send_signal(2)
        time.sleep(0.2)
        assert proc.poll() is None
    finally:
        proc.kill()
        proc.wait()


def test_powershell_verbs():
    ps = PowerShell()
    assert ps.quote("it's") == "'it''s'"
    assert ps.run(["C:\\py\\python.exe", "-m", "switcher"]) == "& 'C:\\py\\python.exe' '-m' 'switcher'"
    assert ps.with_args("claude --dangerously-skip-permissions", ["-n", "a"]) == \
        "claude --dangerously-skip-permissions '-n' 'a'"
    # PowerShell 5.1 has no ||, so "or else" is spelled with the last exit code.
    assert ps.or_else("a --continue", "a") == "a --continue; if ($LASTEXITCODE) { a }"
    assert "||" not in ps.or_else("x", "y")
    assert ps.with_env({"SESSION_NAME": "switcher"}, "x ui") == "$env:SESSION_NAME = 'switcher'; x ui"
    assert ps.in_dir("C:\\w\\my dir", "claude") == "Set-Location -LiteralPath 'C:\\w\\my dir'; if ($?) { claude }"
    assert ps.then_prompt("claude") == "claude"
    assert ps.placeholder() == f"& '{sys.executable}' '-P' '-m' 'switcher' 'placeholder'"
    assert ps.argv("claude") == [POWERSHELL, "-NoProfile", "-NoExit", "-Command", "claude"]


# --- process facts ---

@pytest.fixture
def child():
    proc = subprocess.Popen(["sleep", "600"])
    yield proc
    proc.kill()
    proc.wait()


def test_linux_reads_a_process_from_proc(child):
    procs = linux.ProcProcesses()
    assert procs.alive(child.pid) and procs.parent(child.pid) == os.getpid()
    assert child.pid in procs.children(os.getpid())
    assert procs.command(child.pid) == "sleep 600"


def test_linux_calls_a_zombie_dead(child):
    child.kill()
    time.sleep(0.2)  # exited, but not waited for: a zombie until the fixture reaps it
    assert not linux.ProcProcesses().alive(child.pid)


def test_linux_answers_nothing_for_a_pid_that_is_not_there(tmp_path):
    procs = linux.ProcProcesses(tmp_path)
    assert not procs.alive(5) and procs.parent(5) is None and procs.children(5) == [] and procs.command(5) == ""


needs_ps = pytest.mark.skipif(shutil.which("ps") is None or not Path("/proc/self/stat").exists(),
                              reason="runs the macOS ps code against /proc as the answer key")


@needs_ps
def test_the_macos_process_table_agrees_with_proc(child):
    ps, proc = macos.PsProcesses(), linux.ProcProcesses()
    me = os.getpid()
    assert ps.alive(child.pid) and ps.alive(me)
    assert ps.parent(child.pid) == proc.parent(child.pid) == me
    assert ps.parent(me) == proc.parent(me)
    # ps is its own child of this process while it runs, so it is in its own listing and not in /proc afterwards.
    mine = [p for p in ps.children(me) if not ps.command(p).startswith("ps ")]
    assert sorted(mine) == sorted(proc.children(me))
    assert ps.command(child.pid) == proc.command(child.pid) == "sleep 600"


@needs_ps
def test_the_macos_process_table_calls_a_zombie_and_a_missing_pid_dead(child):
    child.kill()
    time.sleep(0.2)
    ps = macos.PsProcesses()
    assert not ps.alive(child.pid) and not ps.alive(2 ** 22 + 7)
    assert ps.parent(2 ** 22 + 7) is None and ps.children(2 ** 22 + 7) == [] and ps.command(2 ** 22 + 7) == ""


BSD_PS = """\
    1     0 Ss   /sbin/launchd
  412     1 S    /Applications/Ghostty.app/Contents/MacOS/ghostty
  900   412 Ss   -zsh
  950   900 S+   claude --dangerously-skip-permissions -n my agent
  951   950 Z    (node)
  952   950 S    /bin/zsh -c source /Users/u/.claude/shell-snapshots/snap.sh && sleep 5
garbage line
"""


def test_the_macos_process_table_reads_bsd_ps_output():
    asked = []
    ps = macos.PsProcesses(run=lambda argv: asked.append(list(argv)) or BSD_PS)
    assert asked == [["ps", "-A", "-ww", "-o", "pid=,ppid=,stat=,command="]]  # one listing answers everything
    assert ps.alive(950) and not ps.alive(951) and not ps.alive(7)
    assert ps.parent(950) == 900 and ps.children(950) == [951, 952] and ps.children(951) == []
    assert ps.command(950) == "claude --dangerously-skip-permissions -n my agent"
    assert "shell-snapshots/" in ps.command(952)


def test_when_ps_fails_macos_asks_the_kernel_rather_than_call_every_agent_dead():
    def broken(argv):
        raise OSError("no ps")

    ps = macos.PsProcesses(run=broken)
    assert ps.alive(os.getpid()) and not ps.alive(2 ** 22 + 7)
    assert ps.parent(os.getpid()) is None and ps.children(os.getpid()) == []


def test_the_windows_process_table_refuses_what_only_sleep_needs():
    procs = windows.WinProcesses()
    for ask in (procs.parent, procs.children, procs.command):
        with pytest.raises(NotImplementedError):
            ask(1)


# --- the wake channel ---

def test_posix_wake_channel_carries_the_bytes_and_knows_when_nobody_listens(tmp_path):
    h = host.build("linux")
    path = tmp_path / "w.sock"
    assert h.wake_send(path, b"demote a") is False
    sock = h.wake_bind(path)
    try:
        assert h.wake_send(path, b"demote a") is True
        assert sock.recv(4096) == b"demote a"
    finally:
        sock.close()


def test_windows_wake_channel_carries_the_bytes_through_a_localhost_port(tmp_path):
    # UDP on localhost works on every system, so the Windows channel is run for real here.
    h = host.build("win32")
    path = tmp_path / "w.sock"
    assert h.wake_send(path, b"demote a") is False  # no port file: no list
    sock = h.wake_bind(path)
    try:
        assert path.read_text(encoding="utf-8").isdigit()
        assert h.wake_send(path, b"demote a") is True
        time.sleep(0.05)
        assert sock.recv(4096) == b"demote a"
    finally:
        sock.close()
