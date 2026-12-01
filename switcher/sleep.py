"""Sleeping agents: the record kept while an agent's Claude is not running, and how it gets back."""
import json
import os
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable, Sequence

from switcher import host
from switcher.awake import AwakeFlags
from switcher.host import Processes, Shell
from switcher.ordering import state_of
from switcher.review import ReviewMarks
from switcher.sessions import Session, end_session
from switcher.tmuxctl import Tmux, TmuxError

# Plugin commands are registered under the plugin name; the short /bridge-inbox is unknown as a first CLI prompt.
WAKE_PROMPT = "/bridge:bridge-inbox"


@dataclass(frozen=True)
class SleepRecord:
    name: str
    session_id: str
    since: float  # epoch seconds
    dir: str
    cmd: str  # the claude command without its name and resume flags
    pid: int  # the pid that was ended, so bridge can say who went to sleep
    idle_since: float = 0.0  # when it last went idle; a bridge ask after this was never answered, so it wakes it


def marker_path(bridge_sessions_dir: Path, session_id: str) -> Path:
    return Path(bridge_sessions_dir) / f"{session_id}.asleep"


def _iso(epoch: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(epoch))


def _write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _record(text: str) -> SleepRecord | None:
    try:
        data = json.loads(text)
        rec = SleepRecord(**data)
    except (ValueError, TypeError):
        return None
    ok = (all(isinstance(getattr(rec, f), str) for f in ("name", "session_id", "dir", "cmd"))
          and isinstance(rec.since, (int, float)) and isinstance(rec.pid, int)
          and isinstance(rec.idle_since, (int, float)))
    return rec if ok else None


class SleepStore:
    """One file per agent, so the list and a stand-in never write the same file."""

    def __init__(self, sleep_dir: Path, bridge_sessions_dir: Path) -> None:
        self.dir = Path(sleep_dir)
        self.bridge_sessions_dir = Path(bridge_sessions_dir)

    def _path(self, name: str, ext: str) -> Path:
        return self.dir / f"{name}.{ext}"

    def write(self, rec: SleepRecord, screen: str) -> None:
        # The .json is what makes an agent count as asleep, so it lands only once the screen it shows is in place.
        _write_atomic(self._path(rec.name, "screen"), screen)
        _write_atomic(self._path(rec.name, "json"), json.dumps(asdict(rec)))
        _write_atomic(marker_path(self.bridge_sessions_dir, rec.session_id), json.dumps(
            {"name": rec.name, "pid": rec.pid, "since": _iso(rec.since), "waker": "switcher",
             "dir": rec.dir}))

    def read(self, name: str) -> SleepRecord | None:
        try:
            return _record(self._path(name, "json").read_text(encoding="utf-8"))
        except OSError:
            return None

    def names(self) -> set[str]:
        if not self.dir.is_dir():
            return set()
        return {p.stem for p in self.dir.glob("*.json")}

    def screen(self, name: str) -> str:
        try:
            return self._path(name, "screen").read_text(encoding="utf-8")
        except OSError:
            return ""

    def claim(self, name: str) -> SleepRecord | None:
        """Take the right to wake this agent. A rename succeeds for one caller only, so two wakes never both start it."""
        src, dst = self._path(name, "json"), self._path(name, "waking")
        try:
            os.rename(src, dst)
        except OSError:
            return None
        try:
            return _record(dst.read_text(encoding="utf-8"))
        except OSError:
            return None

    def forget(self, name: str) -> None:
        rec = self.read(name)
        if rec is None:
            try:
                rec = _record(self._path(name, "waking").read_text(encoding="utf-8"))
            except OSError:
                rec = None
        if rec is not None:
            marker_path(self.bridge_sessions_dir, rec.session_id).unlink(missing_ok=True)
        for ext in ("json", "waking", "screen"):
            self._path(name, ext).unlink(missing_ok=True)


def resume_command(rec: SleepRecord, message: str | None, shell: Shell | None = None) -> str:
    shell = shell or host.current().shell
    # A leading space keeps a message such as "- fix it" from being read as a flag; Claude ignores the space.
    first = [" " + message if message.startswith("-") else message] if message else []
    named = ["-n", rec.name]
    # An agent that slept before its first prompt has no saved conversation, so --resume exits 1; --session-id then
    # starts one under the same id, as a first start does in launcher.agent_command.
    line = shell.or_else(shell.with_args(rec.cmd, [*named, "--resume", rec.session_id, *first]),
                         shell.with_args(rec.cmd, [*named, "--session-id", rec.session_id, *first]))
    return shell.then_prompt(shell.in_dir(rec.dir, line))


def blocking_children(pid: int, procs: Processes | None = None) -> bool:
    """True while the agent has a background shell or Monitor running, which would die with it.

    Claude starts those, and the bridge watcher, through its shell snapshot; MCP servers it starts directly. The
    watcher is ended on purpose and starts again on wake, so it is the one snapshot child that does not block.
    """
    procs = procs or host.current().processes()
    for child in procs.children(pid):
        cmd = procs.command(child)
        if "shell-snapshots/" in cmd and 'bridge" watch' not in cmd:
            return True
    return False


def sleep_candidates(sessions: Sequence[Session], review: ReviewMarks, slot_pane: str | None, awake: AwakeFlags,
                     now: float, after_s: float, blocking: Callable[[int], bool]) -> list[Session]:
    """Grey agents nobody has needed for `after_s`: not waiting, not ready for review, not working, not on screen."""
    out = []
    for s in sessions:
        if state_of(s) != "idle" or review.mark(s.session_id) is not None or s.pid <= 0:
            continue
        if s.pane_id is None or s.pane_id == slot_pane or awake.is_awake(s.name, now):
            continue
        if now - max(s.status_since, review.seen_at(s.session_id) or 0.0) < after_s:
            continue
        if blocking(s.pid):  # last, because it reads the process table
            continue
        out.append(s)
    return out


def _status_now(sessions_dir: Path, pid: int) -> str | None:
    try:
        data = json.loads((Path(sessions_dir) / f"{pid}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data.get("status") if isinstance(data, dict) else None


def pid_in_pane(pane_pid: int, pid: int, procs: Processes | None = None) -> bool:
    """True if `pid` is the pane's process or descends from it, read from each process's parent."""
    procs = procs or host.current().processes()
    for _ in range(64):  # deep enough for any real shell chain, and it ends even if the parents form a loop
        if pid == pane_pid:
            return True
        parent = procs.parent(pid)
        if parent is None or parent <= 1:
            return False
        pid = parent
    return False


def _owns(tmux: Tmux) -> Callable[[str, int], bool]:
    def owns(pane_id: str, pid: int) -> bool:
        out = tmux.command("display-message", "-p", "-t", pane_id, "#{pane_pid}").strip()
        return out.isdigit() and pid_in_pane(int(out), pid)
    return owns


def put_to_sleep(tmux: Tmux, store: SleepStore, s: Session, cmd: str, stand_in: str, sessions_dir: Path,
                 end: Callable[[int], bool] = end_session, now: float | None = None,
                 still_wanted: Callable[[], bool] = lambda: True,
                 owns: Callable[[str, int], bool] | None = None) -> bool:
    """End an idle agent's Claude and leave its last screen in a stand-in. False, with nothing left behind, if it can't."""
    if s.pane_id is None:
        return False
    written = False
    try:
        screen = tmux.command("capture-pane", "-p", "-e", "-t", s.pane_id)
        # A round can take a while; the user may have put this agent in the slot, or it asked to stay awake, meanwhile.
        if not still_wanted():
            return False
        # A session file left by a crash can name a pid that is now some other process; only end this pane's own.
        if not (owns or _owns(tmux))(s.pane_id, s.pid):
            return False
        # A bridge message or a Monitor can start a turn after the candidates were picked; never end one mid-turn.
        if _status_now(sessions_dir, s.pid) != "shell":
            return False
        store.write(SleepRecord(s.name, s.session_id, time.time() if now is None else now, s.cwd, cmd, s.pid,
                                s.status_since), screen)
        written = True
        if not end(s.pid):
            store.forget(s.name)
            return False
        # If the stand-in ever exits, a shell keeps the pane; a closed pane would make the list forget the sleeper.
        tmux.command("respawn-pane", "-k", "-t", s.pane_id, host.current().shell.then_prompt(stand_in))
    except (TmuxError, OSError):
        if written:
            store.forget(s.name)
        return False
    return True


def wake_from_list(tmux: Tmux, store: SleepStore, name: str, pane_id: str, message: str | None) -> bool:
    """Wake a sleeper without typing into it: its stand-in is replaced by Claude, with the message as an argument."""
    rec = store.claim(name)
    if rec is None:
        return False  # the stand-in, or an earlier wake, got there first
    marker_path(store.bridge_sessions_dir, rec.session_id).unlink(missing_ok=True)
    try:
        tmux.command("respawn-pane", "-k", "-t", pane_id, *host.current().shell.argv(resume_command(rec, message)))
    except TmuxError:
        (store.dir / f"{name}.waking").unlink(missing_ok=True)
        store.write(rec, store.screen(name))  # still asleep, marker and all; the next ask tries again
        return False
    store.forget(name)
    return True


def sleep_and_wake(tmux: Tmux, store: SleepStore, sleeps: Sequence[Session], wakes: dict[str, str],
                   cmd_for: Callable[[str], str | None], stand_in: Callable[[str], str], sessions_dir: Path,
                   end: Callable[[int], bool] = end_session,
                   still_wanted: Callable[[Session], bool] = lambda s: True) -> None:
    """One round of the list's sleep worker: wakes first, since someone is waiting on those."""
    for name, pane_id in wakes.items():
        wake_from_list(tmux, store, name, pane_id, WAKE_PROMPT)
    for s in sleeps:
        cmd = cmd_for(s.name)
        if cmd is not None:  # no roster entry: nothing would know how to start it again
            put_to_sleep(tmux, store, s, cmd, stand_in(s.name), sessions_dir, end=end,
                         still_wanted=lambda s=s: still_wanted(s))
